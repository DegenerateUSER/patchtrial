"""Data-only onboarding and deterministic comparisons for local GET discovery."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

APP = 'patchtrial-discovery-app/v1'
ORACLE = 'patchtrial-discovery-oracle/v1'
SCHEMA = 'patchtrial-local-discovery-receipt/v1'
MODES = ('fix', 'noop', 'omission', 'stale')
NODE = '840d5ee21241ce964443ace2e1dd8224c84e51379b6202e3e93cc716325df356'
CLI = '014b8c37745748d42ee1c69d9d5bf51edfe702f26b81e5e0a9942570fe00c9ba'
NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,63}')
STATIC = re.compile(r'/(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]*')
ROUTE = re.compile(r'/(?:[A-Za-z0-9_-]+|\{[A-Za-z_][A-Za-z0-9_]*\})(?:/(?:[A-Za-z0-9_-]+|\{[A-Za-z_][A-Za-z0-9_]*\}))*/?|/')
TYPES = {'INTEGER', 'TEXT', 'REAL'}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def exact(obj, keys, label):
    require(type(obj) is dict and obj.keys() == set(keys.split()), f'Invalid {label} fields')


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def wire(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('ascii')


def digest(value):
    return sha256(wire(value)).hexdigest()


def load(path):
    def unique(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), 'Duplicate JSON key')
        return result
    with Path(path).open('rb') as stream:
        raw = stream.read(1_048_577)
    require(0 < len(raw) <= 1_048_576, 'Invalid JSON input size')
    result = json.loads(raw, object_pairs_hook=unique)
    wire(result)
    return result


def write(path, value):
    raw = wire(value) + b'\n'
    with path.open('xb') as stream:
        stream.write(raw)
    return sha256(raw).hexdigest()


def identifier(value):
    require(matches(NAME, value), 'Expected a simple SQLite identifier')
    # Only identifiers matching NAME can be interpolated; all row data is bound.
    return '"' + value + '"'


def validate_app(value):
    exact(value, 'schema repository baseline landed launch fixture', 'app')
    require(value['schema'] == APP and matches(r'https://github\.com/[\w.-]+/[\w.-]+\.git', value['repository']),
            'Expected an anonymous GitHub repository URL')
    for name in ('baseline', 'landed'):
        pin = value[name]
        exact(pin, 'commit tree', 'source pin')
        require(all(matches(r'[0-9a-f]{40}', h) for h in pin.values()), 'Invalid source pin')
    require(value['baseline'] != value['landed'], 'Use different reviewed revisions')
    launch = value['launch']
    exact(launch, 'target sqlite_env', 'launch')
    require(matches(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*:[A-Za-z_]\w*', launch['target']) and
            matches(r'[A-Z][A-Z0-9_]{0,62}(?:_URL|_URI)', launch['sqlite_env']) and
            not launch['sqlite_env'].startswith(('LD_', 'PYTHON', 'BASH', 'UVICORN', 'HTTP', 'HTTPS', 'ALL_', 'NO_')),
            'Invalid standard launch target or SQLite URL setting')
    fixture = value['fixture']
    require(type(fixture) is dict and 0 < len(fixture) <= 12, 'Invalid SQLite fixture tables')
    for table, data in fixture.items():
        identifier(table)
        exact(data, 'columns rows', 'fixture table')
        columns, rows = data['columns'], data['rows']
        column_names(columns)
        require(type(rows) is list and len(rows) <= 100 and all(type(row) is list and len(row) == len(columns) and
                all(cell is None or type(cell) in (str, int, float) for cell in row) for row in rows), 'Invalid fixture rows')
    return value


def validate_oracle(value, app):
    exact(value, 'schema operation control counts fixture_counts baseline_status', 'oracle')
    exact(value['operation'], 'method path', 'expected operation')
    exact(value['control'], 'path body', 'control')
    require(value['schema'] == ORACLE and value['operation']['method'] == 'GET' and value['baseline_status'] == 404 and
            all(matches(STATIC, item['path']) for item in (value['operation'], value['control'])) and
            value['operation']['path'] != value['control']['path'], 'Invalid fixed read oracle')
    fields, expected = value['counts'], value['fixture_counts']
    require(type(fields) is dict and 0 < len(fields) <= 12 and type(expected) is dict and expected.keys() == fields.keys()
            and all(matches(NAME, key) and isinstance(table, str) and table in app['fixture'] and
                    type(expected[key]) is int and expected[key] == len(app['fixture'][table]['rows'])
                    for key, table in fields.items()), 'Oracle counts differ from the fixture')
    return value


def seed(db, fixture):
    with db.open('xb'):
        pass
    with closing(sqlite3.connect(db)) as conn, conn:
        for table, data in fixture.items():
            columns = data['columns']
            names = ','.join(column_names(columns))
            types = ','.join(f'{identifier(name)} {kind}' for name, kind in columns)
            conn.execute(f'CREATE TABLE {identifier(table)} ({types})')
            values = ','.join('?' for _ in columns)
            conn.executemany(f'INSERT INTO {identifier(table)} ({names}) VALUES ({values})', data['rows'])
    db.chmod(0o400)


def column_names(columns):
    require(type(columns) is list and 0 < len(columns) <= 32 and
            all(type(col) is list and len(col) == 2 and isinstance(col[1], str) and col[1] in TYPES
                for col in columns), 'Invalid fixture columns')
    names = [identifier(col[0]) for col in columns]
    require(len({name.casefold() for name in names}) == len(names), 'Repeated fixture column')
    return names


def counts(db, fields):
    require(db.is_file() and not db.is_symlink(), 'Missing standalone SQLite fixture')
    with closing(sqlite3.connect(db.as_uri() + '?mode=ro&immutable=1', uri=True)) as conn:
        conn.execute('PRAGMA query_only=ON')
        require(conn.execute('PRAGMA quick_check').fetchall() == [('ok',)], 'Invalid SQLite fixture integrity')
        return {key: conn.execute(f'SELECT COUNT(*) FROM {identifier(table)}').fetchone()[0] for key, table in fields.items()}


def select(parent, candidate):
    def eligible(seal):
        names = [tool['name'] for tool in seal['catalog']['tools']]
        live = set(names)
        require(len(live) == len(names), 'Duplicate live tool name')
        routes = [(path, name) for name, path in seal['routes'].items() if name in live and matches(STATIC, path)]
        require(len({path for path, _ in routes}) == len(routes), 'Duplicate eligible GET path')
        return dict(routes)
    before, after = eligible(parent), eligible(candidate)
    new = after.keys() - before.keys()
    require(len(new) <= 1, 'Discovery needs exactly one unambiguous new static GET')
    if not new:
        return None
    path = next(iter(new))
    return {'tool': after[path], 'path': path}


def validate_catalog(seal):
    exact(seal, 'version cli_sha256 node_sha256 generated_sha256 routes selection catalog catalog_sha256', 'catalog seal')
    require(seal['version'] == '0.1.9' and seal['cli_sha256'] == CLI and seal['node_sha256'] == NODE and
            matches(r'[0-9a-f]{64}', seal['generated_sha256']) and
            seal['catalog_sha256'] == digest({k: v for k, v in seal.items() if k != 'catalog_sha256'}),
            'Catalog provenance or digest mismatch')
    exact(seal['catalog'], 'tools', 'tools/list result')
    tools, routes = seal['catalog']['tools'], seal['routes']
    require(type(tools) is list and 0 < len(tools) <= 64 and type(routes) is dict and
            all(matches(NAME, name) and matches(ROUTE, path)
                for name, path in routes.items()), 'Invalid generated or live tools')
    names = [tool['name'] for tool in tools]
    require(len(set(names)) == len(names) == len(routes) == len(set(routes.values())) and set(names) == routes.keys(),
            'Duplicate or unbound live tool')
    for tool in tools:
        schema = tool['inputSchema']
        if matches(STATIC, routes[tool['name']]):
            require(schema.get('type') == 'object' and schema.get('properties') == {} and not schema.get('required'),
                    'Static GET has unexpected arguments')
    picked = seal['selection']
    if picked is not None:
        require(type(picked) is list and all(matches(ROUTE, path) for path in picked) and
                len(set(picked)) == len(picked) and set(routes.values()) == set(picked),
                'Native projected catalog differs from the reviewed selection')
    return seal


def proposal(app, sources, parent, landed):
    validate_app(app)
    exact(sources, 'baseline landed', 'sources')
    for role, record in sources.items():
        exact(record, 'commit tree archive_sha256 files_sha256', 'source export')
        require(all(record[k] == app[role][k] for k in ('commit', 'tree')) and
                all(matches(r'[0-9a-f]{64}', record[k]) for k in ('archive_sha256', 'files_sha256')),
                'Source export pins do not match')
    validate_catalog(parent)
    validate_catalog(landed)
    require(parent['selection'] is None and landed['selection'] is None, 'Review needs both full live catalogs')
    chosen = select(parent, landed)
    require(chosen is not None, 'No newly discovered static GET to review')
    return {'app': app, 'sources': sources, 'parent': parent, 'landed': landed, 'operation': chosen}


def projection(review):
    return sorted(set(review['parent']['routes'].values()) & set(review['landed']['routes'].values()))


def validate_projection(review, live):
    chosen = review['operation']['tool']
    full = review['landed']
    expected = {name: path for name, path in full['routes'].items() if name != chosen}
    tools = {item['name']: item for item in full['catalog']['tools'] if item['name'] != chosen}
    require(live['selection'] == projection(review) and live['routes'] == expected and
            {item['name']: item for item in live['catalog']['tools']} == tools and
            live['generated_sha256'] != full['generated_sha256'] and select(review['parent'], live) is None,
            'Projection must omit only the newly discovered tool')


def verify(receipt):
    exact(receipt, 'schema mode review approved_binding approval_sha256 oracle namespace catalog observations', 'receipt')
    mode, review, oracle = receipt['mode'], receipt['review'], receipt['oracle']
    require(receipt['schema'] == SCHEMA and mode in MODES, 'Invalid receipt scope')
    exact(review, 'app sources parent landed operation', 'review')
    require(proposal(review['app'], review['sources'], review['parent'], review['landed']) == review,
            'Invalid reviewed operation')
    validate_oracle(oracle, review['app'])
    op = review['operation']
    require(op['path'] == oracle['operation']['path'], 'Discovered path differs from independent oracle')
    pinned = review['landed'] if mode in ('fix', 'stale') else review['parent']
    binding = {'review_sha256': digest(review), 'oracle_sha256': digest(oracle), 'mode': mode,
               'catalog_sha256': pinned['catalog_sha256']}
    require(receipt['approved_binding'] == binding and receipt['approval_sha256'] == digest(binding),
            'Missing digest-bound approval')
    ns = receipt['namespace']
    require(ns['inner'] != ns['outer'] and ns['interfaces'] == ['lo'] and ns['default_routes'] == [] and
            ns['architecture'] == 'aarch64', 'Missing no-egress isolation evidence')
    live = validate_catalog(receipt['catalog'])
    obs = receipt['observations']
    exact(obs, 'baseline candidate calls', 'observations')
    if mode in ('omission', 'stale'):
        validate_projection(review, live)
        require(obs == {'baseline': None, 'candidate': None, 'calls': []},
                'Projected catalog did not hold before every app dispatch')
        return {'status': 'HOLD', 'reason': 'STALE_SYNAPSE_CATALOG' if mode == 'stale' else 'OPERATION_OMITTED',
                'mcp_calls': 0, 'app_dispatches': 0}
    require(live == pinned, 'Live catalog does not match pre-dispatch approval')
    for state, role in ((obs['baseline'], 'baseline'), (obs['candidate'], 'landed' if mode == 'fix' else 'baseline')):
        exact(state, 'source control observation trace oracle_before oracle_after db_before db_after', 'app observation')
        require(state['source'] == review['sources'][role] and state['control'] == {'status': 200, 'body': oracle['control']['body']}
                and matches(r'[0-9a-f]{64}', state['db_before']) and state['db_before'] == state['db_after']
                and state['oracle_before'] == state['oracle_after'] == oracle['fixture_counts'],
                'App health, source or independent read-only state differs')
        status = oracle['baseline_status'] if role == 'baseline' else 200
        want = [{'method': 'GET', 'path': oracle['control']['path'], 'status': 200},
                {'method': 'GET', 'path': op['path'], 'status': status}]
        require(state['trace'] == want, 'Upstream access trace differs from permitted calls')
        require(state['observation']['status'] == status and
                (status != 200 or wire(state['observation']['body']) == wire(state['oracle_before'])),
                'Unexpected stock app response')
    if mode == 'noop':
        require(obs['calls'] == [] and select(review['parent'], live) is None and
                obs['baseline']['db_before'] == obs['candidate']['db_before'], 'Invalid same-tree no-op')
        return {'status': 'HOLD', 'reason': 'SAME_TREE_OPERATION_ABSENT', 'mcp_calls': 0, 'app_dispatches': 4}
    require(len(obs['calls']) == 1 and obs['calls'][0] == {'tool': op['tool'], 'arguments': {},
            'catalog_sha256': live['catalog_sha256'], 'body': obs['candidate']['observation']['body']} and
            obs['baseline']['db_before'] == obs['candidate']['db_before'], 'Missing genuine reviewed result or identical fixture')
    return {'status': 'VERIFIED', 'reason': 'DISCOVERED_GET_MATCHES_SQLITE', 'mcp_calls': 1, 'app_dispatches': 4}
