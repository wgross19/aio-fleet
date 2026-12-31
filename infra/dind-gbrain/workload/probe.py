import sys, hashlib, time
import os, subprocess as sp, uuid, json, urllib.request as u, math, re
from pathlib import Path

assert os.environ["GB_FIELD"] == "@SESSION@"
home = "/data/aio/gbrain-home"


def run(args, inp=""):
    r = sp.run(args, input=inp, text=True, capture_output=True, timeout=55)
    if r.returncode:
        print(
            "failed",
            args[1],
            r.returncode,
            re.findall(
                "unreachable|unavailable|error|unsupported|dimension|unknown|invalid|refused|timeout|permission|missing",
                r.stderr.lower(),
            )[:8],
        )
        raise RuntimeError
    return r.stdout.strip()


def cli(*args, inp=""):
    return run(["gosu", "gbrain", "env", "HOME=" + home, "gbrain", *args], inp)


docs = [
    (
        "case-amber",
        "A veterinarian treated a kitten for fleas and gave the young feline its rabies vaccine.",
        "pet doctor immunizing cats",
    ),
    (
        "case-cobalt",
        "An electrician replaced a tripped circuit breaker inside the distribution panel after an overload.",
        "restoring household power after blown fuse",
    ),
    (
        "case-jade",
        "The baker kneaded dough with yeast and waited for it to rise before placing the loaf in a hot oven.",
        "making sourdough bread",
    ),
]
for slug, body, q in docs:
    if sys.argv[1] != "seed":
        continue
    cli(
        "put",
        slug,
        "--source-id",
        "default",
        "--content-origin",
        "tool_output",
        "--request-id",
        str(uuid.uuid4()),
        inp=f"---\ntitle: {slug}\ntype: note\n---\n\n# {slug}\n\n{body}\n",
    )
    print("put", slug, flush=True)
