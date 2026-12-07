"""Stage, review, replay, and verify the local read-only discovery flow."""
from argparse import ArgumentParser
import asyncio
import http.client
import json
import os
from pathlib import Path
import subprocess

import model as m
import runtime as rt


def read_receipt(path, expected):
    m.require(m.matches(r'[0-9a-f]{64}', expected) and rt.checksum(path) == expected, 'Receipt SHA-256 mismatch')
    payload = m.load(path)
    m.exact(payload, 'receipt verdict', 'record')
    result = m.verify(payload['receipt'])
    m.require(result == payload['verdict'], 'Recorded verdict does not match offline recomputation')
    return result


def get(port, path):
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    try:
        connection.request('GET', path, headers={'Accept': 'application/json'})
        response = connection.getresponse()
        raw = response.read(65_537)
        m.require(len(raw) <= 65_536, 'App JSON exceeds read limit')
        return {'status': response.status, 'body': json.loads(raw)}
    finally:
        connection.close()


def paths(root):
    return {kind: root / kind for kind in ('baseline', 'landed')}


def verify_sources(root, staged):
    for role, source in paths(root).items():
        m.require(rt.tree_fingerprint(source) == staged['sources'][role]['files_sha256'],
                  'Staged source bytes changed after pinning')


def stage(app_path, base, fix, root):
    app = m.validate_app(m.load(app_path))
    root.mkdir(mode=0o700)
    dirs = paths(root)
    pins = {kind: rt.export(source, app[kind], app['repository'], dirs[kind],
                           parent=app['baseline']['commit'] if kind == 'landed' else None)
            for kind, source in (('baseline', base), ('landed', fix))}
    m.write(root / 'staged.json', {'app': app, 'sources': pins})


async def discover(tools, source, work, selection=None):
    entry, pins = rt.build(tools, source, work, selection)
    async with rt.session(entry) as client:
        return await rt.seal(client, pins)


async def review(root, tools, work, output):
    staged = m.load(root / 'staged.json')
    verify_sources(root, staged)
    sources = paths(root)
    base = await discover(tools, sources['baseline'], work / 'baseline-scan')
    fix = await discover(tools, sources['landed'], work / 'landed-scan')
    proposal = m.proposal(staged['app'], staged['sources'], base, fix)
    checked = m.digest(proposal)
    m.write(output, {'review': proposal, 'review_sha256': checked})
    print(json.dumps({'review_sha256': checked, 'operation': proposal['operation'],
                      'parent_tools': sorted(base['routes']), 'landed_tools': sorted(fix['routes']),
                      'generated_sha256': fix['generated_sha256']}, sort_keys=True), flush=True)


def observe(approved, role, source, py, oracle, work):
    app = approved['app']
    with rt.application(source, py, app['launch'], app['fixture'], oracle, work) as (port, state):
        state['source'] = approved['sources'][role]
        state['control'] = get(port, oracle['control']['path'])
        m.require(state['control'] == {'status': 200, 'body': oracle['control']['body']}, 'Positive app control failed')
        state['observation'] = get(port, approved['operation']['path'])
    return state


async def dispatch(approved, source, py, oracle, work, entry, pins, expect):
    app, op = approved['app'], approved['operation']
    with rt.application(source, py, app['launch'], app['fixture'], oracle, work) as (port, state):
        # Recheck within the same stdio session directly bound to stock app.
        async with rt.session(entry, f'http://127.0.0.1:{port}') as client:
            live = await rt.seal(client, pins)
            m.require(live == expect and rt.checksum(entry) == live['generated_sha256'], 'Live catalog changed before dispatch')
            state['source'] = approved['sources']['landed']
            state['control'] = get(port, oracle['control']['path'])
            m.require(state['control'] == {'status': 200, 'body': oracle['control']['body']}, 'Positive app control failed')
            result = await client.call_tool(op['tool'], {})
            raw = result.model_dump(mode='json', by_alias=True, exclude_none=True)
            m.require(not raw.get('isError'), 'The genuine generated HTTP tool failed')
            body = raw.get('structuredContent')
            if body is None:
                blocks = raw['content']
                m.require(len(blocks) == 1 and blocks[0]['type'] == 'text', 'Missing generated MCP JSON result')
                body = json.loads(blocks[0]['text'])
            state['observation'] = {'status': 200, 'body': body}
    return state, {'tool': op['tool'], 'arguments': {}, 'body': body, 'catalog_sha256': live['catalog_sha256']}


async def run(root, tools, work, py, claim_path, reviewed_sha, oracle_path, approved_oracle, mode, output, ns):
    staged = m.load(root / 'staged.json')
    verify_sources(root, staged)
    saved = m.load(claim_path)
    m.exact(saved, 'review review_sha256', 'proposal envelope')
    approved = saved['review']
    m.require(m.digest(approved) == saved['review_sha256'] == reviewed_sha, 'Explicit reviewed digest is required')
    m.require(m.proposal(staged['app'], staged['sources'], approved['parent'], approved['landed']) == approved,
              'Review must match the staged actual source pair')
    oracle = m.validate_oracle(m.load(oracle_path), approved['app'])
    m.require(m.digest(oracle) == approved_oracle, 'Explicit preregistered oracle digest is required')
    m.require(oracle['operation']['path'] == approved['operation']['path'], 'Independent oracle did not match the discovered route')
    sources = paths(root)
    role = 'baseline' if mode == 'noop' else 'landed'
    pinned = approved['landed'] if mode in ('fix', 'stale') else approved['parent']
    binding = {'review_sha256': reviewed_sha, 'oracle_sha256': approved_oracle, 'mode': mode,
               'catalog_sha256': pinned['catalog_sha256']}
    projection = m.projection(approved) if mode in ('stale', 'omission') else None
    entry, pins = rt.build(tools, sources[role], work / 'candidate-scan', projection)
    obs = {'baseline': None, 'candidate': None, 'calls': []}
    async with rt.session(entry) as client:
        live = await rt.seal(client, pins)
    if mode in ('fix', 'noop'):
        m.require(live == pinned, 'Catalog drift: did not start application')
        base = await discover(tools, sources['baseline'], work / 'baseline-scan')
        m.require(base == approved['parent'], 'Parent catalog differs from the review')
        obs['baseline'] = observe(approved, 'baseline', sources['baseline'], py, oracle, work / 'baseline-app')
        if mode == 'fix':
            obs['candidate'], call = await dispatch(approved, sources[role], py, oracle, work / 'candidate-app', entry, pins, pinned)
            obs['calls'].append(call)
        else:
            obs['candidate'] = observe(approved, role, sources[role], py, oracle, work / 'candidate-app')
    record = {'schema': m.SCHEMA, 'mode': mode, 'review': approved, 'oracle': oracle, 'catalog': live, 'namespace': ns,
              'approved_binding': binding, 'approval_sha256': m.digest(binding), 'observations': obs}
    verify_sources(root, staged)
    verdict = m.verify(record)
    checksum = m.write(output, {'receipt': record, 'verdict': verdict})
    print(json.dumps({'mode': mode, 'sha256': checksum, **verdict}, sort_keys=True), flush=True)


def main():
    parser = ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    setup = commands.add_parser('stage', help='Check and export local reviewed public Git pins')
    for arg in ('app', 'base', 'fix', 'root'):
        setup.add_argument('--' + arg, type=Path, required=True)
    listing = commands.add_parser('review', help='Discover actual source delta; no oracle or tool name input')
    replay = commands.add_parser('run', help='Apply an explicitly approved review')
    for command in (listing, replay):
        for arg in ('root', 'tools', 'work', 'output'):
            command.add_argument('--' + arg, type=Path, required=True)
        command.add_argument('--outer', required=True)
    replay.add_argument('--mode', choices=m.MODES, required=True)
    replay.add_argument('--reviewed-sha256', required=True)
    replay.add_argument('--oracle-sha256', required=True, help='Canonical JSON hash of the preregistered oracle')
    for arg in ('app-python', 'proposal', 'oracle'):
        replay.add_argument('--' + arg, type=Path, required=True)
    checker = commands.add_parser('verify', help='Recompute the saved verdict without app or Synapse')
    checker.add_argument('--receipt', type=Path, required=True)
    checker.add_argument('--sha256', required=True)
    args = parser.parse_args()
    os.umask(0o077)
    if args.command == 'verify':
        print(json.dumps(read_receipt(args.receipt, args.sha256), sort_keys=True))
    elif args.command == 'stage':
        stage(args.app.resolve(), args.base.resolve(), args.fix.resolve(), args.root.resolve())
    else:
        ns = rt.namespace(args.outer)
        output = args.output.absolute()
        m.require(not output.exists() and not output.is_symlink(), 'Evidence path already exists')
        work = args.work.resolve()
        work.mkdir(mode=0o700)
        if args.command == 'review':
            asyncio.run(review(args.root.resolve(), args.tools.resolve(), work, output))
        else:
            # Do not resolve a venv's python symlink to the system interpreter.
            asyncio.run(run(args.root.resolve(), args.tools.resolve(), work, args.app_python.absolute(),
                            args.proposal, args.reviewed_sha256, args.oracle, args.oracle_sha256, args.mode, output, ns))


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        raise SystemExit(f'Discovery stopped: {error}') from error
