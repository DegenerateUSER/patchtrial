"""Constrained model selection for reviewed functional cases in self-hosted mode."""
import asyncio
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import signal
import ssl
from tempfile import TemporaryDirectory

import httpx

from .patch_lab_provider import strict_json

PROVIDERS = ('codex', 'openai')
IDENTIFIER = re.compile(r'[a-z][a-z0-9_]{0,39}', re.ASCII)
MODEL = re.compile(r'[A-Za-z0-9_.-]{1,80}', re.ASCII)
POLICY = (
    'Choose one of the listed identifiers for the reviewed functional test. '
    'Return only the specified JSON object. Do not run tools, browse, read files, '
    'or supply code, commands, network requests, or a new test.'
)
MAX_ANSWER = 65_536
TIMEOUT = 60


class ModelUnavailable(ValueError):
    """The selected provider did not return an accepted choice."""


def _codex_config():
    location = os.environ.get('PATCHTRIAL_CODEX_HOME', '')
    home = Path(location)
    binary = shutil.which('codex')
    if not location or not binary or not home.is_absolute() or not home.is_dir():
        return None
    return Path(binary).resolve(), home.resolve()


def _openai_config():
    model = os.environ.get('PATCHTRIAL_OPENAI_MODEL', '')
    key = os.environ.get('PATCHTRIAL_OPENAI_API_KEY', '')
    if not MODEL.fullmatch(model) or not re.fullmatch(r'[A-Za-z0-9_-]{12,512}', key):
        return None
    return model, key


def available():
    """Report local setup, without reading or returning any login credentials."""
    return {'codex': _codex_config() is not None, 'openai': _openai_config() is not None}


def _gemini_config():
    model = os.environ.get('PATCHTRIAL_GEMINI_MODEL', '')
    key = os.environ.get('PATCHTRIAL_GEMINI_API_KEY', '')
    if not MODEL.fullmatch(model) or not re.fullmatch(r'[A-Za-z0-9_-]{12,512}', key):
        return None
    return model, key


async def _request_gemini(instruction, schema, *, policy=POLICY):
    config = _gemini_config()
    if config is None:
        raise ModelUnavailable('Configure a Gemini model and API key on this runner first.')
    model, key = config
    body = {
        'systemInstruction': {'parts': [{'text': policy}]},
        'contents': [{'parts': [{'text': instruction}]}],
        'generationConfig': {'responseMimeType': 'application/json', 'responseJsonSchema': schema},
    }
    url = f'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent'
    try:
        async with asyncio.timeout(TIMEOUT), httpx.AsyncClient(trust_env=False, verify=ssl.create_default_context()) as client:
            async with client.stream('POST', url, json=body, headers={'x-goog-api-key': key}) as response:
                if response.status_code != 200:
                    raise ModelUnavailable(f'Gemini returned HTTP {response.status_code}.')
                answer = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=8192):
                    answer.extend(chunk)
                    if len(answer) > MAX_ANSWER:
                        raise ValueError
        candidate, = strict_json(answer)['candidates']
        if candidate['finishReason'] != 'STOP':
            raise ValueError
        raw = ''.join(part['text'] for part in candidate['content']['parts'] if not part.get('thought'))
        if not raw:
            raise ValueError
        return raw
    except ModelUnavailable:
        raise
    except (TimeoutError, httpx.HTTPError, KeyError, TypeError, ValueError, RecursionError, UnicodeError) as exc:
        raise ModelUnavailable('Gemini did not return a completed proposal.') from exc


def _parse_choice(raw, choices):
    try:
        payload = strict_json(raw)
        if type(payload) is not dict or set(payload) != {'choice'}:
            raise ValueError
        answer = payload['choice']
        if type(answer) is not str or answer not in choices:
            raise ValueError
        return answer
    except (ValueError, TypeError, RecursionError, UnicodeError) as exc:
        raise ModelUnavailable('The model did not return an offered choice.') from exc


async def _request_openai(instruction, schema, *, policy=POLICY):
    config = _openai_config()
    if config is None:
        raise ModelUnavailable('Configure an OpenAI model and API key on this runner first.')
    model, key = config
    body = {
        'model': model, 'instructions': policy, 'input': instruction, 'store': False,
        'max_output_tokens': 1024,
        'text': {'format': {'type': 'json_schema', 'name': 'patchtrial_choice', 'strict': True, 'schema': schema}},
    }
    try:
        async with asyncio.timeout(TIMEOUT), httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
            async with client.stream('POST', 'https://api.openai.com/v1/responses', json=body,
                                     headers={'Authorization': f'Bearer {key}', 'Accept-Encoding': 'identity'},
                                     timeout=TIMEOUT) as response:
                response.raise_for_status()
                answer = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=8192):
                    answer.extend(chunk)
                    if len(answer) > MAX_ANSWER:
                        raise ValueError
        value = strict_json(answer)
        if value['status'] != 'completed':
            raise ValueError
        messages = [item for item in value['output'] if item['type'] == 'message' and item['role'] == 'assistant']
        message, = messages
        part, = message['content']
        if part['type'] != 'output_text' or not isinstance(part['text'], str):
            raise ValueError
        return part['text']
    except (TimeoutError, httpx.HTTPError, KeyError, TypeError, ValueError, RecursionError, UnicodeError) as exc:
        raise ModelUnavailable('The OpenAI request did not return a completed choice. Check the runner configuration.') from exc


async def _request_codex(instruction, schema, *, policy=POLICY, model=None):
    config = _codex_config()
    if config is None:
        raise ModelUnavailable('Configure and sign into Codex on this runner first.')
    binary, home = config
    env = {name: os.environ[name] for name in ('HOME', 'PATH', 'LANG', 'LC_ALL', 'TMPDIR', 'USER', 'LOGNAME') if name in os.environ}
    env['CODEX_HOME'] = str(home)
    with TemporaryDirectory(prefix='patchtrial-model-') as work:
        schema_file = Path(work, 'choice-schema.json')
        result_file = Path(work, 'choice.json')
        schema_file.write_text(json.dumps(schema), encoding='utf-8')
        try:
            model_args = ("--model", model) if model else ()
            process = await asyncio.create_subprocess_exec(
                str(binary), 'exec', '--ignore-user-config', '--ignore-rules', '--ephemeral',
                '--skip-git-repo-check', '--sandbox', 'read-only', '--disable', 'shell_tool',
                '--disable', 'hooks', '--disable', 'plugins', '--enable', 'skip_host_skill_discovery',
                '-c', 'web_search="disabled"', '--output-schema', str(schema_file),
                '--output-last-message', str(result_file), *model_args, '-', cwd=work, env=env,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL, start_new_session=True,
            )
            try:
                async with asyncio.timeout(TIMEOUT):
                    await process.communicate((policy + '\n\n' + instruction).encode('utf-8'))
            except BaseException:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await process.wait()
                raise
            if process.returncode != 0 or result_file.is_symlink():
                raise ValueError
            with result_file.open('rb') as stream:
                raw = stream.read(MAX_ANSWER + 1)
            if not raw or len(raw) > MAX_ANSWER:
                raise ValueError
            return raw.decode('utf-8')
        except (OSError, TimeoutError, ValueError) as exc:
            raise ModelUnavailable('Codex did not return a choice. Check the CLI version and sign-in on this runner.') from exc


def _schema(choices):
    return {'type': 'object', 'properties': {'choice': {'type': 'string', 'enum': list(choices)}},
            'required': ['choice'], 'additionalProperties': False}


def choice_provenance(provider, instruction, choices, raw):
    """Reconstruct provider evidence from the bounded, reviewed model exchange."""
    if provider not in PROVIDERS or type(raw) is not str or len(raw) > MAX_ANSWER:
        raise ModelUnavailable('Invalid model evidence.')
    schema = _schema(choices)
    return {'choice': _parse_choice(raw, choices), 'provider': provider,
            'request_sha256': sha256(json.dumps([POLICY, instruction, schema], sort_keys=True).encode()).hexdigest(),
            'response_sha256': sha256(raw.encode()).hexdigest()}


async def choose(provider, instruction, choices):
    """Select among trusted recipe/edit identifiers, never from raw repository instructions."""
    choices = tuple(choices)
    if (provider not in PROVIDERS or type(instruction) is not str or not 0 < len(instruction) <= 8000
            or not 1 <= len(choices) <= 12
            or any(type(choice) is not str or not IDENTIFIER.fullmatch(choice) for choice in choices)
            or len(set(choices)) != len(choices)):
        raise ModelUnavailable('Provide a configured model and a supported review choice.')
    request = _request_codex if provider == 'codex' else _request_openai
    raw = await request(instruction, _schema(choices))
    return choice_provenance(provider, instruction, choices, raw) | {'response': raw}
