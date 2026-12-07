"""Review, replay and independently check pinned functional Linux coverage cases."""
import argparse
import asyncio
from contextlib import asynccontextmanager, contextmanager
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from threading import Thread
from uuid import uuid4


HERE = Path(__file__).resolve().parent
SCHEMA = 'patchtrial-linux-coverage/v1'
ROUTE = '/replay/fixture'
TOOL = 'replay_fixture'
CLI = '014b8c37745748d42ee1c69d9d5bf51edfe702f26b81e5e0a9942570fe00c9ba'
NODE = '840d5ee21241ce964443ace2e1dd8224c84e51379b6202e3e93cc716325df356'
MODES = ('fix', 'noop', 'stale')


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def wire(data):
    return json.dumps(data, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def digest(data):
    return sha256(wire(data)).hexdigest()


def sha(path):
    return sha256(path.read_bytes()).hexdigest()


def save(path, data):
    with path.open('xb') as stream:
        stream.write(wire(data) + b'\n')


def load(path):
    def unique(pairs):
        data = dict(pairs)
        require(len(data) == len(pairs), 'Duplicate JSON key')
        return data

    with path.open('rb') as stream:
        raw = stream.read(1_048_577)
    require(0 < len(raw) <= 1_048_576, 'Invalid evidence size')
    return json.loads(raw, object_pairs_hook=unique)


def case_module(case_id):
    registry = load(HERE / 'cases.json')
    stem = registry.get(case_id)
    require(isinstance(stem, str) and re.fullmatch(r'[a-z][a-z0-9_]+', stem), 'Unknown curated case')
    case = importlib.import_module(stem)
    require(case.CASE == case_id and case.EXPECTED_BASE != case.EXPECTED_FIX, 'Invalid case contract')
    return case


def identity(case):
    return {'case': case.CASE, 'url': case.URL, 'base': case.BASE, 'fix': case.FIX,
            'baseline': case.EXPECTED_BASE, 'landed': case.EXPECTED_FIX, 'adapter_sha256': sha(Path(case.__file__)),
            'runner_sha256': sha(Path(__file__))}


def git(*arguments):
    env = os.environ | {'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_TERMINAL_PROMPT': '0'}
    return subprocess.check_output(['git', '-c', 'credential.helper=', *map(str, arguments)], text=True,
                                   env=env, stdin=subprocess.DEVNULL, timeout=15).strip()


def check_sources(case, sources):
    require(git('-C', sources[0], 'rev-parse', 'HEAD') == case.BASE and
            git('-C', sources[1], 'show', '-s', '--format=%H%n%P', 'HEAD').splitlines() == [case.FIX, case.BASE],
            'Pinned first-parent pair differs')
    for source in sources:
        require(not git('-C', source, 'status', '--porcelain', '--untracked-files=all'), 'Source checkout is dirty')


def catalog_shape(seal, revision):
    require(seal['revision'] == revision and seal['version'] == '0.1.9' and seal['cli_sha256'] == CLI and
            seal['node_sha256'] == NODE and seal['operation'] == f'POST {ROUTE}' and
            all(re.fullmatch('[a-f0-9]{64}', seal[key]) for key in ('generated_sha256', 'contract_sha256')),
            'Invalid generated catalog provenance')
    tools = seal['catalog']['tools']
    require(len(tools) == 1 and tools[0]['name'] == TOOL and
            tools[0]['inputSchema']['type'] == 'object' and tools[0]['inputSchema'].get('properties') == {} and
            not tools[0]['inputSchema'].get('required') and
            seal['catalog_sha256'] == digest({k: v for k, v in seal.items() if k != 'catalog_sha256'}),
            'Malformed MCP tool catalog or seal')


def build(case, revision, tools, work):
    work.mkdir()
    description = f'Replay the fixed local {case.CASE} functional fixture using catalog revision {revision}.'
    contract = (f'from fastapi import FastAPI\napp = FastAPI()\n\n@app.post("{ROUTE}")\n'
                f'def {TOOL}() -> dict:\n    """{description}"""\n    raise NotImplementedError()\n')
    (work / 'app.py').write_text(contract)
    node = tools / 'node-v22.20.0-linux-arm64/bin/node'
    cli = tools / 'synapse/node_modules/@2ndbrainlabs-ai/synapse-cli/dist/index.js'
    require(sha(node) == NODE and sha(cli) == CLI, 'Runtime pin mismatch')
    env = os.environ | {'PATH': f'{node.parent}:{os.environ["PATH"]}', 'SYNAPSE_TELEMETRY': '0'}
    command = [node, cli]
    require(subprocess.check_output([*command, '--version'], cwd=work, env=env, text=True, timeout=8).strip() == '0.1.9',
            'Wrong official Synapse version')
    with (work / 'generation.log').open('wb') as log:
        subprocess.run([*command, 'build', '--auto', '--local', '--provider', 'ollama', '--llm-base-url', 'http://127.0.0.1:1',
                        '--server-name', 'patchtrial-' + case.CASE, '--discover', '--endpoints', f'POST {ROUTE}'],
                       cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, timeout=25, check=True)
    entry = work / 'synapse_auto_server.py'
    require(entry.is_file() and not entry.is_symlink() and 'Generated by Synapse' in entry.read_text(), 'Missing generated server')
    return entry, {'revision': revision, 'version': '0.1.9', 'cli_sha256': CLI, 'node_sha256': NODE,
                   'operation': f'POST {ROUTE}', 'contract_sha256': sha(work / 'app.py'), 'generated_sha256': sha(entry)}


@asynccontextmanager
async def mcp(entry, url):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(command=sys.executable, args=['-I', '-B', str(entry)], cwd=entry.parent,
                                   env={'ENDPOINT_BASE_URL': url, 'PATH': os.defpath, 'NO_PROXY': '127.0.0.1',
                                        'SYNAPSE_TELEMETRY': '0'})
    with (entry.parent / 'mcp.log').open('w') as log:
        async with asyncio.timeout(90), stdio_client(params, errlog=log) as (read, write):
            async with ClientSession(read, write) as client:
                await client.initialize()
                yield client


async def seal(client, pins):
    raw = (await client.list_tools()).model_dump(mode='json', by_alias=True, exclude_none=True)
    result = pins | {'catalog': raw}
    result['catalog_sha256'] = digest(result)
    catalog_shape(result, pins['revision'])
    return result


@contextmanager
def bridge(case, source, scratch, app_tool):
    trace, errors = [], []

    class FixtureHandler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            if self.path != ROUTE or trace or self.headers.get('Transfer-Encoding') or self.headers.get('Content-Length', '0') not in ('0', ''):
                self.send_error(403)
                return
            trace.append({'method': 'POST', 'path': ROUTE, 'status': 500})
            try:
                body = wire(case.run(source, scratch, app_tool))
                require(len(body) <= 65536, 'Observation too large')
            except Exception as error:
                errors.append(error)
                self.send_error(500)
                return
            trace[-1]['status'] = 200
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with HTTPServer(('127.0.0.1', 0), FixtureHandler) as server:
        worker = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        worker.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}', trace, errors
        finally:
            server.shutdown()
            worker.join(timeout=5)


async def capture(case, revision, tools, work, source, app_tool, allowed):
    entry, pins = build(case, revision, tools, work)
    with bridge(case, source, work / 'app-run', app_tool) as (url, trace, errors):
        async with mcp(entry, url) as client:
            live = await seal(client, pins)
            if allowed is None or live != allowed:
                require(not trace, 'Unauthorized dispatch')
                return {'catalog': live, 'trace': trace, 'tool_result': None}
            result = await client.call_tool(TOOL, {})
            if errors:
                raise ValueError(f'Fixture failed: {errors[0]}') from errors[0]
            require(not result.isError and len(trace) == 1 and trace[0]['status'] == 200, 'Generated call did not run exactly once')
            payload = result.structuredContent
            if payload is None:
                require(len(result.content) == 1 and result.content[0].type == 'text', 'Missing MCP observation')
                payload = json.loads(result.content[0].text)
            return {'catalog': live, 'trace': trace, 'tool_result': payload}


def recompute(case, receipt):
    review = receipt['review']
    mode = review['mode']
    require(mode in MODES and review['identity'] == identity(case) and receipt['schema'] == SCHEMA and
            receipt['approved_sha256'] == digest(review), 'Review pins or approval do not match')
    require(receipt['namespace']['inner'] != receipt['namespace']['outer'] and receipt['namespace']['interfaces'] == ['lo'],
            'Missing isolation evidence')
    approved = review['catalog']
    catalog_shape(approved, 'A')
    candidate = receipt['candidate']
    live = candidate['catalog']
    if mode == 'stale':
        catalog_shape(live, 'B')
        require(live['catalog'] != approved['catalog'] and live['generated_sha256'] != approved['generated_sha256'] and
                candidate['trace'] == [] and candidate['tool_result'] is None and
                receipt['baseline'] is None, 'Stale-control dispatch or missing drift')
        return {'status': 'HOLD', 'reason': 'STALE_SYNAPSE_CATALOG', 'generated_calls': 0}
    baseline = receipt['baseline']
    for capture in (baseline, candidate):
        require(capture['catalog'] == approved and capture['trace'] == [{'method': 'POST', 'path': ROUTE, 'status': 200}],
                'Approved tool did not dispatch once per build')
    require(baseline['tool_result'] == case.EXPECTED_BASE, 'Baseline did not reproduce the preregistered observation')
    require(candidate['tool_result'] == (case.EXPECTED_FIX if mode == 'fix' else case.EXPECTED_BASE),
            'Candidate did not match the preregistered observation')
    return {'status': 'VERIFIED' if mode == 'fix' else 'HOLD',
            'reason': 'FIX_MATCHED_INDEPENDENT_OBSERVATION' if mode == 'fix' else 'NOOP_REPRODUCED_BASELINE',
            'generated_calls': 2}


async def execute(args, case):
    check_sources(case, (args.base, args.fix))
    inner = os.readlink('/proc/self/ns/net')
    interfaces = sorted(name for _, name in socket.if_nameindex())
    require(inner != args.outer and interfaces == ['lo'], 'Expected an isolated loopback-only namespace')
    if args.phase == 'review':
        c = await capture(case, 'A', args.tools, args.work / 'review', args.base, args.app_tool, None)
        for mode in MODES:
            review = {'mode': mode, 'identity': identity(case), 'catalog': c['catalog']}
            save(args.evidence / f'{mode}-proposal.json', {'review': review, 'review_sha256': digest(review)})
        return
    saved = load(args.evidence / f'{args.mode}-proposal.json')
    review = saved['review']
    require(review['identity'] == identity(case) and review['mode'] == args.mode and
            args.approved == saved['review_sha256'] == digest(review), 'Approval does not bind this proposal')
    catalog_shape(review['catalog'], 'A')
    approved = review['catalog']
    stale = args.mode == 'stale'
    baseline = None if stale else await capture(case, 'A', args.tools, args.work / 'baseline', args.base, args.app_tool, approved)
    candidate = await capture(case, 'B' if stale else 'A', args.tools, args.work / 'candidate',
                              args.base if args.mode == 'noop' else args.fix, args.app_tool, approved)
    receipt = {'schema': SCHEMA, 'run_id': uuid4().hex, 'review': review, 'approved_sha256': args.approved,
               'baseline': baseline, 'candidate': candidate, 'namespace': {'outer': args.outer, 'inner': inner, 'interfaces': interfaces}}
    receipt['result'] = recompute(case, receipt)
    path = args.evidence / f'{args.mode}-receipt.json'
    save(path, receipt)
    print(json.dumps({'mode': args.mode, 'sha256': sha(path), **receipt['result']}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('review', 'run', 'verify'))
    parser.add_argument('case')
    parser.add_argument('--evidence', required=True, type=Path)
    parser.add_argument('--mode', choices=MODES)
    parser.add_argument('--approved')
    parser.add_argument('--checksum')
    for name in ('tools', 'work', 'base', 'fix', 'app-tool'):
        parser.add_argument('--' + name, type=Path)
    parser.add_argument('--outer')
    args = parser.parse_args()
    case = case_module(args.case)
    if args.phase == 'verify':
        path = args.evidence / f'{args.mode}-receipt.json'
        require(sha(path) == args.checksum, 'Receipt SHA-256 mismatch')
        receipt = load(path)
        result = recompute(case, receipt)
        require(receipt['review']['mode'] == args.mode and result == receipt['result'], 'Offline verdict differs')
        print(json.dumps({'mode': args.mode, 'sha256': args.checksum, **result}))
        return
    asyncio.run(execute(args, case))


if __name__ == '__main__':
    main()
