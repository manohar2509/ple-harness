"""The ask list: split at the start, pinned under the instruction, checked once at the finish. No model."""
import asyncio, os, sys, tempfile, time
HARNESS = os.environ.get("HARNESS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, HARNESS)
import stages.quality as quality

res = []
def check(name, ok, detail=""):
    res.append(ok); print(("PASS " if ok else "FAIL ") + name + (f" [{detail}]" if detail else ""))

class Reply:
    def __init__(self, text): self.text = text

class Session:
    def __init__(self, instruction, root):
        self.instruction, self.root, self.logs = instruction, root, []
    async def log(self, text): self.logs.append(text)
    def time_left(self): return 3600
    async def exec(self, command, timeout):
        p = await asyncio.create_subprocess_shell(command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, _ = await p.communicate()
        return {"output": out.decode(), "exit_code": p.returncode}

class Agent(quality.Quality):
    def __init__(self, instruction, root, replies):
        self.session = Session(instruction, root)
        self.messages = [{"role": "system", "content": "s"}, {"role": "user", "content": instruction}]
        self.replies, self.sent = list(replies), []
        self._root = root
    def root(self): return self._root
    async def complete(self, tool_choice, messages=None, effort=None, reserve=None):
        self.sent.append(messages)
        return Reply(self.replies.pop(0))

d = tempfile.mkdtemp(prefix="ple_asks_")
os.makedirs(os.path.join(d, "output"))
mark = quality.START_MARK
os.makedirs(os.path.dirname(mark), exist_ok=True)
open(mark, "w").close(); os.utime(mark, (time.time() - 10, time.time() - 10))
open(os.path.join(d, "output", "memo.md"), "w").write("The governing criterion is reached at 118 min.\n")

LONG = "Write the memo. " + "I need the governing criterion and its time. Tell me where the rework belongs. " * 10
agent = Agent(LONG, d, ["1. The governing criterion and its time\n2. Where the rework belongs\nnot a list line",
                        "2: no statement of where the rework belongs"])
from config import OBJECTIVE_HINT  # noqa: E402

asyncio.run(agent.list_asks())
check("asks are parsed from a numbered list", agent.asks == ["The governing criterion and its time", "Where the rework belongs"], str(agent.asks))
check("asks are pinned under the instruction", "2. Where the rework belongs" in agent.messages[1]["content"])
missing = asyncio.run(agent.unanswered_asks("final answer"))
check("the coverage check names the unanswered request", len(missing) == 1 and "request 2" in missing[0], str(missing))
check("the coverage check sees the delivered file's text", "118 min" in agent.sent[-1][1]["content"])
check("the coverage check runs once", asyncio.run(agent.unanswered_asks("x")) == [])

short = Agent("Write output/a.md.", d, [])
asyncio.run(short.list_asks())
check("a short instruction makes no side call", short.asks == [] and short.sent == [])
none = Agent(LONG, d, ["1. Only one"])
asyncio.run(none.list_asks())
check("a list of fewer than two asks is dropped", none.asks == [] and none.messages[1]["content"] == LONG)

# the same call names the sentence that ranks valid results by a quantity, where the wording rule did not see it
RANKED = LONG + "Of two layouts that satisfy every rule we take the one that needs less copper."
QUOTE = "Of two layouts that satisfy every rule we take the one that needs less copper."
two = "1. The governing criterion and its time\n2. Where the rework belongs\n"
ranked = Agent(RANKED, d, [two + f'SCORED: "{QUOTE}"'])
check("the wording rule alone does not see this sentence", ranked.scored_words() == [])
asyncio.run(ranked.list_asks())
check("a scored quantity named by the call is taken, and the worker is told to compare designs",
      ranked.scored_words() == [QUOTE] and len(ranked.asks) == 2 and QUOTE in ranked.messages[1]["content"].split("listed so that none")[1]
      and "several clearly different designs" in ranked.messages[1]["content"], str(ranked.scored_words()))
numbered = Agent(RANKED, d, [two + f"3. **SCORED:** {QUOTE}"])
asyncio.run(numbered.list_asks())
check("a numbered line of that kind is no request", numbered.scored_words() == [QUOTE] and len(numbered.asks) == 2, str(numbered.asks))
invented = Agent(RANKED, d, [two + "SCORED: The design with the lowest embodied carbon wins the competition."])
asyncio.run(invented.list_asks())
check("a sentence that the task does not hold is not taken", invented.scored_words() == [] and "SCORED" not in invented.messages[1]["content"]
      and "several clearly different designs" not in invented.messages[1]["content"])
seen = Agent(LONG + "The design at the lowest cost scores higher.", d, [two + "**SCORED:** The design at the lowest cost scores higher."])
asyncio.run(seen.list_asks())
check("one that the wording rule sees is not repeated", seen.scored_words() == ["The design at the lowest cost scores higher."]
      and "several clearly different designs" not in seen.messages[1]["content"])

other = Agent(LONG + "The design at the lowest cost scores higher. " + QUOTE, d,
              [two + f"SCORED: {QUOTE}"])
other.messages[0] = {"role": "system", "content": OBJECTIVE_HINT.format(quote=" / ".join(other.scored_words()))}
asyncio.run(other.list_asks())
check("the call's sentence replaces the pattern's in the instructions", other.scored_words() == [QUOTE] and QUOTE in other.messages[0]["content"]
      and "lowest cost" not in other.messages[0]["content"], other.messages[0]["content"])

glm = Agent(LONG, d, ["<tool_call>read_file<arg_key>path</arg_key><arg_value>task.md</arg_value></tool_call>"])
asyncio.run(glm.list_asks())
check("a side call answered with a tool call in text gives no asks", glm.asks == [] and glm.messages[1]["content"] == LONG)
acted = Agent(LONG, d, ["1. The governing criterion and its time\n2. Where the rework belongs", "NONE"])
asyncio.run(acted.list_asks())
acted.actions = {"k": {"tool": "apps__openproject_create_work_package", "status": "ok", "result": "created #41"}}
missing = asyncio.run(acted.unanswered_asks("answer"))
sent = acted.sent[-1][1]["content"]
check("the coverage check sees actions taken in the task's applications",
      "apps__openproject_create_work_package (ok): created #41" in sent and missing == [], sent[-400:])

print(f"\n{sum(res)}/{len(res)} passed")
raise SystemExit(0 if all(res) else 1)
