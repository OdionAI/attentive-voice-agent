"""Opt-in model settings for the dedicated Wema worker."""
import json
from pathlib import Path

MODEL = 'gemini-3.5-flash-lite'
KEY = Path('/opt/attentive/wema-secrets/vertex.json')
TARGET = '/run/secrets/wema-vertex.json'
BIND = f'{KEY}:{TARGET}:ro'


def configure(env, binds):
    if env.get('AGENT_NAME') != 'sales-girl-agent-en-wema-exact':
        raise RuntimeError('Expected the dedicated Wema worker')
    if any(b.split(':')[1] == TARGET and b != BIND for b in binds):
        raise RuntimeError('Conflicting Vertex credential mount')
    if BIND not in binds:
        binds.append(BIND)
    env.update(LLM_PROVIDER='google', GOOGLE_GENAI_USE_VERTEXAI='true',
               GOOGLE_CLOUD_PROJECT='odion-momo', GOOGLE_CLOUD_LOCATION='global',
               GOOGLE_APPLICATION_CREDENTIALS=TARGET)
    for suffix in ('DEFAULT', 'EN', 'FR'):
        env['GOOGLE_LLM_MODEL_' + suffix] = MODEL
        env['GOOGLE_LLM_BACKUP_MODEL_' + suffix] = MODEL
    return {k: v for k, v in env.items() if k.startswith('GOOGLE_LLM_') or k in (
        'LLM_PROVIDER', 'GOOGLE_GENAI_USE_VERTEXAI', 'GOOGLE_CLOUD_PROJECT',
        'GOOGLE_CLOUD_LOCATION', 'GOOGLE_APPLICATION_CREDENTIALS')}


def verify(old, env, binds, run):
    if KEY.is_symlink() or KEY.stat().st_uid or KEY.stat().st_mode & 0o077:
        raise RuntimeError('Expected a private root-owned Wema credential')
    if json.loads(KEY.read_text()).get('client_email') != 'wema-saw-vertex@odion-momo.iam.gserviceaccount.com':
        raise RuntimeError('Unexpected Wema identity')
    settings = configure(env, binds)
    args = [item for k, v in settings.items() for item in ('-e', f'{k}={v}')]
    run('docker', 'run', '--rm', '-v', BIND, *args, '--entrypoint', 'python',
        old['Image'], '-c', PROBE, timeout=60)
    print('Wema Vertex streaming passed:', MODEL)


PROBE = """
import asyncio, os
from livekit.agents import llm
from livekit.plugins import google

async def probe():
    model = google.LLM(model=os.environ['GOOGLE_LLM_MODEL_EN'])
    ctx = llm.ChatContext()
    ctx.add_message(role='user', content='Reply with OK.')
    try:
        async with model.chat(chat_ctx=ctx) as stream:
            text = ''
            async for chunk in stream:
                if chunk.delta and chunk.delta.content:
                    text += chunk.delta.content
            if not text.strip():
                raise RuntimeError('Empty Vertex stream')
    finally:
        await model.aclose()

asyncio.run(probe())
"""
