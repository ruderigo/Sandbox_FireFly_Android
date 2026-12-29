"""Every sentence the engine writes for the screen exists in the app's three languages.

    python3 run_sentences.py          (needs nothing but Python)

The engine says why a message failed, why a Stump doesn't answer or why an address is refused in
English, and keeps some of it with the message. The screen finds that sentence among its English texts
(strings.xml, said_*) and shows the phone's language instead (ui/Said.kt). So a sentence that is changed
or added here without its text there would stay in English: this test finds it.
"""
import ast, os, re, sys
import xml.dom.minidom as minidom
HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "app", "src", "main")
fails = 0
def check(name, ok, detail=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail and not ok else ""))
    fails += 0 if ok else 1

# ---------------------------------------------------------------- the app's texts
def texts(lang):
    x = minidom.parse(os.path.join(SRC, "res", "values" + lang, "strings.xml"))
    out = {}
    for e in x.getElementsByTagName("string"):
        t = "".join(c.data for c in e.childNodes if c.nodeType in (3, 4))
        out[e.getAttribute("name")] = t.replace("\\'", "'").replace('\\"', '"').replace("\\n", "\n").replace("%%", "%")
    return out
EN, FR, ES = texts(""), texts("-fr"), texts("-es")
said = {k: v for k, v in EN.items() if k.startswith("said_")}
HOLE = "\u25a1"                                 # what a name or a number leaves in a sentence
shape = lambda t: re.sub(r"%\d\$s", HOLE, t)
shapes = {shape(v): k for k, v in said.items()}

# ---------------------------------------------------------------- the engine's sentences
# Where they are given: the function, and which of its arguments is one (a number, or a name).
GIVEN = {"dm_failed": [1], "dm_not_sent": [2], "on_http_error": [0], "_verify_set": [1], "set_online": [1, "reason"],
         "update_dm": ["reason"], "update_message": ["reason"], "_save": ["auth_detail"], "_set_room": [1, "why"], "Unsure": [0],
         "move_wifi": ["note"], "add_line": [3], "set": ["detail"]}
# ...and the functions whose answers are sentences (alone, or second in a pair).
ANSWERS = {"net_reason", "why_not", "_send_piece", "_post_json", "_key_to_seal", "seal_dm", "seal_voice", "_confirm"}
NOT_SENTENCES = re.compile(r"^(\W*%s?\W*|[\W\d_]*|(/\w+|#)%s.*|HTTP %s|AUTH-\w+ ?%s?)*$" % ((HOLE,) * 4))

def strings(node):
    """The sentences an expression can give."""
    if isinstance(node, ast.Constant):
        return [node.value] if isinstance(node.value, str) else []
    if isinstance(node, ast.JoinedStr):
        return ["".join(v.value if isinstance(v, ast.Constant) else HOLE for v in node.values)]
    if isinstance(node, ast.IfExp):
        return strings(node.body) + strings(node.orelse)
    if isinstance(node, ast.BoolOp):
        return [s for v in node.values for s in strings(v)]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return [a + b for a in strings(node.left) or [HOLE] for b in strings(node.right) or [HOLE]]
    if isinstance(node, ast.Subscript):
        return strings(node.value)
    if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "str" and node.args:
        return strings(node.args[0])
    return []
found = {}                                      # sentence -> where
P = os.path.join(SRC, "python", "firefly")
for name in sorted(os.listdir(P)):
    if not name.endswith(".py"): continue
    tree = ast.parse(open(os.path.join(P, name), encoding="utf-8").read())
    def put(node):
        for s in strings(node):
            if not NOT_SENTENCES.match(s) and re.search(r"[A-Za-z]{2,}", s): found.setdefault(s, f"{name}:{node.lineno}")
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            f = getattr(n.func, "attr", None) or getattr(n.func, "id", None)
            for a in GIVEN.get(f, ()):
                if isinstance(a, int):
                    if len(n.args) > a: put(n.args[a])
                else:
                    for k in n.keywords:
                        if k.arg == a: put(k.value)
        elif isinstance(n, ast.FunctionDef) and n.name in ANSWERS:
            for r in ast.walk(n):
                if isinstance(r, ast.Return) and r.value is not None:
                    put(r.value.elts[1] if isinstance(r.value, ast.Tuple) and len(r.value.elts) == 2 else r.value)
        elif isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) and n.targets[0].id in ("NO_VOICE", "KEY_CHANGED"):
            put(n.value)
        elif isinstance(n, ast.Assign) and name in ("radio.py", "stump.py") and (getattr(n.targets[0], "id", "") == "why"
                                                                                  or getattr(n.targets[0], "attr", "") == "reason"):
            put(n.value)
        elif isinstance(n, ast.Assign) and (getattr(n.targets[0], "id", "") == "FIELD_NAMES"        # [image], [file]
                                            or getattr(n.targets[0], "attr", "") == "sync_state"):
            for v in n.value.values if isinstance(n.value, ast.Dict) else [n.value]: put(v)
        elif isinstance(n, ast.FunctionDef) and n.name == "sync_status":        # the propagation node's sync
            for d in ast.walk(n):
                if isinstance(d, ast.Dict):
                    for v in d.values: put(v)
        elif isinstance(n, ast.Dict):           # {"error": "..."} and {"warn": "..."} answered to the screen
            for k, v in zip(n.keys, n.values):
                if isinstance(k, ast.Constant) and k.value in ("error", "warn"): put(v)
        elif isinstance(n, ast.Raise) and isinstance(n.exc, ast.Call) and getattr(n.exc.func, "id", "") == "ValueError" and name == "core.py":
            if n.exc.args: put(n.exc.args[0])

def known(s):
    """In the texts, alone or behind one that introduces it ("not sent: …")."""
    if s in shapes: return True
    for t in shapes:
        if t.endswith(": " + HOLE) and s.startswith(t[:-1]) and s != t:
            return s[len(t) - 1:] == HOLE or known(s[len(t) - 1:])
    return False
if __name__ == "__main__":
    missing = {s: w for s, w in found.items() if not known(s)}
    for s, w in sorted(missing.items(), key=lambda x: x[1]): print(f"  {w}  {s!r}")
    check(f"the engine's {len(found)} sentences are among the app's texts", not missing, f"{len(missing)} missing")
    check("...in French and Spanish too", not [k for k in said if k not in FR or k not in ES])
    check("...translated, with the same names and numbers in them", not [k for k in said if EN[k] in (FR.get(k), ES.get(k))
          or any(sorted(re.findall(r"%\d\$s", EN[k])) != sorted(re.findall(r"%\d\$s", x.get(k, ""))) for x in (FR, ES))],
          [k for k in said if EN[k] in (FR.get(k), ES.get(k))])
    kt = open(os.path.join(SRC, "java", "io", "github", "ruderigo", "firefly", "ui", "Said.kt"), encoding="utf-8").read() \
        if os.path.exists(os.path.join(SRC, "java", "io", "github", "ruderigo", "firefly", "ui", "Said.kt")) else ""
    check("...and the screen looks for each of them", sorted(re.findall(r"R\.string\.(said_\w+)", kt)) == sorted(said),
          sorted(set(re.findall(r"R\.string\.(said_\w+)", kt)) ^ set(said)))
    print("ALL SENTENCE TESTS PASSED" if fails == 0 else f"{fails} SENTENCE TEST(S) FAILED")
    sys.stdout.flush(); sys.exit(1 if fails else 0)
