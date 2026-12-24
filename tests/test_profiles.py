"""Each model's own profile by its MODEL_NAME: context window, compaction point and
reasoning effort, with the environment overriding them. No model, no network."""
import json, os, re, subprocess, sys

HARNESS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
res = []
def check(name, ok, detail=""):
    res.append(ok); print(("PASS " if ok else "FAIL ") + name + (f" [{detail}]" if detail else ""))

PROBE = """
import json, config
from harness import Agent
class S:
    instruction = ''; workdir = '/tmp'; mcp_servers = []; limits = {}
a = Agent(S())
print(json.dumps({"window": config.CONTEXT_TOKENS, "compact": config.COMPACT_AT_TOKENS,
                  "effort": config.EFFORT, "compact_at": a.compact_at()}))
"""

def profile(model, **extra):
    env = {k: v for k, v in os.environ.items()
           if k not in ("MODEL_CONTEXT_TOKENS", "COMPACT_AT_TOKENS", "REASONING_EFFORT")}
    env.update(MODEL_NAME=model, **extra)
    out = subprocess.run([sys.executable, "-c", PROBE], capture_output=True, text=True, cwd=HARNESS, env=env)
    return json.loads(out.stdout.strip().splitlines()[-1]) if out.returncode == 0 else {"error": out.stderr[-400:]}

opus = profile("claude-opus-5-5")
check("Claude Opus 5.5: a 1M window, compaction at 400k, max effort",
      opus == {"window": 1000000, "compact": 400000, "effort": "max", "compact_at": 400000}, str(opus))
neon = profile("gemini-4-neon")
check("Gemini: its 1,048,576-token window, compaction at 800k, high effort",
      neon == {"window": 1048576, "compact": 800000, "effort": "high", "compact_at": 800000}, str(neon))
oss = profile("gpt-oss-120b")
check("gpt-oss: its 131,072-token window and compaction at 82k, high effort",
      oss["window"] == 131072 and oss["compact"] == 82000 and oss["effort"] == "high" and oss["compact_at"] <= 82000, str(oss))
bedrock_oss = profile("openai.gpt-oss-120b")
check("gpt-oss under its Bedrock name gets the same profile", bedrock_oss == oss, str(bedrock_oss))
glm = profile("glm-5.2")
check("GLM: window unknown until reported, compaction at 150k, max effort",
      glm == {"window": 0, "compact": 150000, "effort": "max", "compact_at": 150000}, str(glm))
check("GLM on Bedrock keeps max effort and no gpt-oss window", profile("zai.glm-5")["effort"] == "max"
      and profile("zai.glm-5")["window"] == 0)
check("Kimi: high effort, window unknown, compaction at 150k",
      profile("moonshotai.kimi-k2.5") == {"window": 0, "compact": 150000, "effort": "high", "compact_at": 150000})
check("gemma is not taken for gemini", profile("gemma-4-26b")["window"] == 0)
low = profile("claude-opus-5-5", MODEL_CONTEXT_TOKENS="200000", COMPACT_AT_TOKENS="120000", REASONING_EFFORT="high")
check("the environment overrides a profile", low["window"] == 200000 and low["compact"] == 120000
      and low["effort"] == "high" and low["compact_at"] == 120000, str(low))

for name in ("submission.yaml", os.path.join("local", "submission.bedrock.yaml")):
    text = open(os.path.join(HARNESS, name)).read()
    body = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    check(f"{name} fixes no window, compaction point or effort for every model",
          not any(k in body for k in ("MODEL_CONTEXT_TOKENS", "COMPACT_AT_TOKENS", "REASONING_EFFORT")))

sys.path.insert(0, HARNESS)
import types
from core.gateway import Gateway
declared = re.search(r"^model_api: (\S+)", open(os.path.join(HARNESS, "submission.yaml")).read(), re.M).group(1)
check("the entry declares Gemini 4 Hydrogen, with Gemini's window and high effort", declared == "google-cloud/gemini-4-hydrogen"
      and profile(declared.split("/")[1]) == {"window": 1048576, "compact": 800000, "effort": "high", "compact_at": 800000}, declared)
side = types.SimpleNamespace(effort={"reasoning_effort": "high"}, sending_effort={"reasoning_effort": "low"}, refused_efforts=set())
check("an endpoint that refuses a side call's level keeps the worker's own",
      Gateway.drop_effort(side, "400 - reasoning_effort 'low' is not supported")
      and side.effort == {"reasoning_effort": "high"} and side.refused_efforts == {"low"}, str(side.effort))
g = types.SimpleNamespace(effort={"reasoning_effort": "max"})
stepped = Gateway.drop_effort(g, "Error code: 400 - reasoning_effort 'max' is invalid; expected one of low, medium, high")
check("an endpoint that refuses max but takes high gets high", stepped and g.effort == {"reasoning_effort": "high"}, str(g.effort))
dropped = Gateway.drop_effort(g, "Error code: 400 - reasoning_effort is not supported by this model")
check("an endpoint that refuses reasoning effort altogether gets none", dropped and g.effort == {}, str(g.effort))
g = types.SimpleNamespace(effort={"reasoning_effort": "max"})
check("max with no level named in the error is dropped, as before",
      Gateway.drop_effort(g, "unrecognized parameter reasoning_effort") and g.effort == {})

print(f"\n{sum(res)}/{len(res)} passed")
sys.exit(0 if all(res) else 1)
