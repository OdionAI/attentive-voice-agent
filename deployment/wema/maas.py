"""Pin the dedicated Wema worker to Huawei's OpenAI-compatible endpoint."""
import json

MODEL = "deepseek-v4.1-flash-1214"
BASE = "https://api-ap-southeast-1.modelarts-maas.com/v2"
SOURCE = "odion-recovery-lagos-voice-1"


def configure(env, source):
    if env.get("AGENT_NAME") != "sales-girl-agent-en-wema-exact":
        raise RuntimeError("Expected the dedicated Wema worker")
    if source.get("RVC_LAB_DEEPSEEK_BASE_URL", "").rstrip("/") != BASE:
        raise RuntimeError("Unexpected Odion Huawei endpoint")
    key = source.get("RVC_LAB_DEEPSEEK_API_KEY", "").strip()
    if not key or key == "EMPTY":
        raise RuntimeError("Missing Huawei MaaS credential")
    settings = dict(LLM_PROVIDER="openai_compatible", QWEN_LLM_BASE_URL=BASE,
                    QWEN_LLM_API_KEY=key, QWEN_LLM_DISABLE_THINKING="true")
    for lang in ("DEFAULT", "EN", "FR"):
        settings["QWEN_LLM_MODEL_" + lang] = MODEL
    env.update(settings)
    return settings


def verify(env, run):
    source = json.loads(run("docker", "inspect", SOURCE))[0]["Config"]["Env"]
    settings = configure(env, dict(item.split("=", 1) for item in source))
    # Pass settings only over stdin. Keep credentials out of argv and CI logs.
    result = run("docker", "exec", "-i", "wema-main", "python", "-B", "-c", PROBE,
                 input=json.dumps(settings), timeout=60)
    if result != "OK":
        raise RuntimeError("Huawei MaaS streaming failed")
    print("Wema MaaS streaming passed:", MODEL)


PROBE = """
import sys, json, os
os.environ.update(json.load(sys.stdin))
import asyncio, os, logging
logging.disable(logging.CRITICAL)
from livekit.agents import llm
from livekit.plugins import openai
async def probe():
    model = openai.LLM(model=os.environ['QWEN_LLM_MODEL_EN'], base_url=os.environ['QWEN_LLM_BASE_URL'],
                       api_key=os.environ['QWEN_LLM_API_KEY'], temperature=0,
                       extra_body={'chat_template_kwargs':{'enable_thinking':False},
                                   'thinking':{'type':'disabled'}, 'reasoning_effort':'none'})
    ctx = llm.ChatContext()
    ctx.add_message(role='user', content='Reply with OK.')
    try:
        async with model.chat(chat_ctx=ctx) as stream:
            text = ''
            async for chunk in stream:
                if chunk.delta and chunk.delta.content:
                    text += chunk.delta.content
            if not text.strip():
                raise RuntimeError("Empty stream")
    finally:
        await model.aclose()
try:
    asyncio.run(probe())
    print('OK')
except Exception as exc:
    print(type(exc).__name__,getattr(exc,'status_code',None))
    raise SystemExit(1)
"""
