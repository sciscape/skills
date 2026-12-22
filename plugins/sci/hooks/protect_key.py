#!/usr/bin/env python3
"""PreToolUse hook: keep the SCI private signing key out of the model's reach.

The `sci` CLI reads the key itself when it signs or votes, so the model never
needs the key's contents. This hook refuses tool calls that would read, copy,
overwrite or search the private key, and lets everything else through.
Public keys, config.json and other files stay readable.

It is a guardrail, not a sandbox: a command built to hide the path (for
example, assembled from fragments at run time, encoded, or written to a script
file that a later call runs) can still get past it. Its job is to stop the
accidental reads an agent makes while doing ordinary work, without getting in
the way of that work.

Protected files: every *.pem in $SCI_HOME (default ~/.sci) except *.pub.pem,
plus the key path named in $SCI_HOME/config.json. On macOS and Windows paths
are compared case-insensitively, because ~/.SCI/KEY.pem opens the same file.

Covered:
- Read, Edit, Write, MultiEdit, NotebookEdit and NotebookRead on a key
  (symlinks and relative paths are resolved).
- Codex's apply_patch, on a patch that adds, updates, moves or deletes a key,
  whether Codex sends it as apply_patch or runs `apply_patch` in a shell command.
  Codex sends its shell commands as Bash, so the Bash checks below cover them.
- Grep whose path (or, with no path, the working directory) is a key, the key
  folder, or any folder that contains them: Grep also searches hidden folders.
- Bash commands, split into simple commands on ; && || | & newlines, ( ),
  $( ) and backticks, that name a key or the key folder (directly, by glob,
  after `cd`, or through a variable set earlier in the same command, such as
  `D=~/.sci; cat $D/key.pem`), with any program except `sci` itself. `sci`
  means: the bare name `sci` or the path `shutil.which("sci")` returns,
  `uv run [options] sci`, `uvx [--from sci-protocol] sci`, or
  `python3 -m pysci`. Input redirection from a key is refused even for sci.
- Recursive readers (grep -r, rg, ag, find -exec, cp -r, rsync, tar, zip -r,
  scp -r) pointed at a folder that contains the key folder, such as `~`.
- Interpreter code (python -c, node -e, bash -c, eval, awk programs,
  heredocs fed to an interpreter) that mentions a key.
- Output of a listing that names a key piped into xargs, or passed to a reader
  through $( ).

Allowed on purpose: metadata-only programs on the key (ls, stat, test, [,
chmod, chown, du, touch, file, find without -exec), echo/printf arguments and
`git commit -m` messages (text, not files), grep patterns, and heredoc bodies
written to a file (text, not commands).

Not covered (accepted limits):
- Obfuscated paths (`cat ~/.s""ci/key.pem` aside, which shell quoting removal
  handles; but e.g. `cat $(echo fi9zY2k= | base64 -d)/key.pem`), loop variables
  (`for f in ~/.sci/*.pem; do cat $f; done` is refused for naming the key in
  the loop list, not for the cat), and scripts written in one call and run in
  a later one.
- `while read` loops and other ways of feeding a file name through stdin,
  other than xargs.
- MCP file tools (for example a filesystem MCP server's read_file): only Claude
  Code's own tools are matched in hooks.json.
- Commands the hook cannot parse at all are refused only when their text
  mentions the key folder, $SCI_HOME or a key.
"""

from __future__ import annotations

import contextlib
import fnmatch
import glob
import json
import os
import re
import shlex
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

FILE_TOOLS = {"Read", "Edit", "Write", "MultiEdit", "NotebookEdit", "NotebookRead"}
SEARCH_TOOLS = {"Grep"}
# Codex edits files with apply_patch, matched by hooks.json's Edit and Write.
# Its tool_input is {"command": "<patch text>"}; these lines name the files.
# Codex ignores blank space around these lines, so an indented one still counts.
PATCH_TOOL = "apply_patch"
PATCH_COMMANDS = {"apply_patch", "applypatch"}
PATCH_PATH_RE = re.compile(
    r"^[ \t]*\*\*\*[ \t]+(?:Add File|Update File|Delete File|Move to):[ \t]*(.+)$", re.M
)
PATCH_REASON = "this patch writes, moves or deletes the SCI private signing key"

# Case-insensitive path comparison where the filesystem usually is.
CASE_INSENSITIVE = sys.platform in ("darwin", "win32")

PUNCT = "();<>|&`"
OPS_RE = re.compile(r"&[<>]+|[<>]+&?|[;&|]+|[()`]")
HEREDOC_RE = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]*)'|\"([^\"\n]*)\"|\\?([^\s;&|<>()'\"]+))")
PLACEHOLDER_RE = re.compile(r"__SCI_HEREDOC_(\d+)__")
ASSIGN_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\+?=(.*)", re.S)
VAR_RE = re.compile(
    r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?:[:]?[-=+?][^}]*)?\}|\$([A-Za-z_][A-Za-z0-9_]*)"
)
SUBST_RE = re.compile(r"\$\(((?:[^()]|\([^()]*\))*)\)|`([^`]*)`")
PEM_RE = re.compile(r"(?<!\.pub)\.pem")
PYTHON_RE = re.compile(r"python(3(\.\d+)?)?")

KEYWORDS = {"if", "then", "else", "elif", "do", "while", "until", "!", "{", "}", "fi", "done"}
WRAPPERS = {
    "sudo",
    "doas",
    "env",
    "command",
    "builtin",
    "nohup",
    "time",
    "exec",
    "nice",
    "timeout",
    "stdbuf",
    "ionice",
    "caffeinate",
}
WRAPPER_VALUE_OPTS = {
    "sudo": {"-u", "-g", "-p", "-C", "-D", "-r", "-t", "-U", "-h"},
    "doas": {"-u", "-C"},
    "env": {"-u", "-C", "--unset", "--chdir"},
    "nice": {"-n", "--adjustment"},
    "timeout": {"-s", "-k", "--signal", "--kill-after"},
    "stdbuf": {"-i", "-o", "-e"},
    "ionice": {"-c", "-n", "-p"},
}
UV_VALUE_OPTS = {
    "--with",
    "--with-editable",
    "--with-requirements",
    "--python",
    "-p",
    "--project",
    "--directory",
    "--package",
    "--extra",
    "--group",
    "--only-group",
    "--no-group",
    "--env-file",
    "--index",
    "--default-index",
    "--index-url",
    "-i",
    "--extra-index-url",
    "--find-links",
    "-f",
    "--config-file",
    "--cache-dir",
    "--index-strategy",
    "--keyring-provider",
    "--resolution",
    "--prerelease",
    "--exclude-newer",
    "--link-mode",
    "--refresh-package",
    "--reinstall-package",
    "--upgrade-package",
    "-P",
    "--no-binary-package",
    "--no-build-package",
    "--config-setting",
    "-C",
    "--color",
    "--python-preference",
    "--allow-insecure-host",
    "--from",
}
SCI_PACKAGE_RE = re.compile(r"sci-protocol([=<>!~@\[ ].*)?")

TEXT = {"echo", "printf", "true", "false", ":"}
METADATA = {
    "ls",
    "stat",
    "test",
    "[",
    "[[",
    "chmod",
    "chown",
    "chgrp",
    "du",
    "touch",
    "file",
    "mkdir",
    "realpath",
    "readlink",
    "basename",
    "dirname",
    "tree",
    "lsattr",
    "getfacl",
    "which",
    "type",
    "exa",
    "eza",
    "popd",
}
SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "fish"}
CODE = {
    "node",
    "nodejs",
    "deno",
    "bun",
    "ruby",
    "perl",
    "php",
    "awk",
    "gawk",
    "mawk",
    "nawk",
    "Rscript",
    "lua",
    "osascript",
    "pwsh",
    "powershell",
    "pypy",
    "pypy3",
    "tclsh",
}
GREPS = {"grep", "egrep", "fgrep", "zgrep"}
ALWAYS_RECURSIVE = {"rg", "ag", "ack", "ugrep", "pt"}
GREP_VALUE_OPTS = {
    "-e",
    "-f",
    "-m",
    "-A",
    "-B",
    "-C",
    "-d",
    "-D",
    "--regexp",
    "--file",
    "--max-count",
    "--after-context",
    "--before-context",
    "--context",
    "--include",
    "--exclude",
    "--exclude-dir",
    "--exclude-from",
    "--label",
    "--binary-files",
    "--devices",
    "--directories",
    "--color",
    "--colour",
}
RG_VALUE_OPTS = GREP_VALUE_OPTS | {
    "-g",
    "--glob",
    "--iglob",
    "-t",
    "--type",
    "-T",
    "--type-not",
    "-j",
    "--threads",
    "-M",
    "--max-columns",
    "-r",
    "--replace",
    "--max-depth",
    "--type-add",
    "--sort",
    "--sortr",
    "--pre",
    "--pre-glob",
    "--ignore-file",
    "--encoding",
    "-E",
    "--engine",
    "--max-filesize",
    "--path-separator",
    "--colors",
    "--context-separator",
    "-G",
    "--file-search-regex",
    "--ignore",
    "--depth",
    "-p",
    "--path-to-ignore",
}
FIND_EXEC = {"-exec", "-execdir", "-ok", "-okdir"}


def fold(text: str) -> str:
    return os.path.normcase(text).casefold() if CASE_INSENSITIVE else text


def sci_home() -> Path:
    return Path(os.path.expanduser(os.environ.get("SCI_HOME") or "~/.sci"))


def protected_keys(home: Path) -> set[str]:
    keys: set[str] = set()
    for pem in glob.glob(str(home / "*.pem")):
        if not fold(pem).endswith(".pub.pem"):
            keys.add(os.path.realpath(pem))
    keys.add(os.path.realpath(home / "key.pem"))
    try:
        config = json.loads((home / "config.json").read_text(encoding="utf-8"))
        key = config.get("key") if isinstance(config, dict) else None
        if isinstance(key, str) and key and "\x00" not in key:
            key = os.path.expanduser(key)
            keys.add(os.path.realpath(key))
            if not os.path.isabs(key):
                keys.add(os.path.realpath(home / key))
    except (OSError, ValueError):
        pass
    return keys


@dataclass
class Ctx:
    home: Path
    keys: set[str]
    cwd: str
    vars: dict[str, str] = field(default_factory=dict)
    depth: int = 0

    def __post_init__(self) -> None:
        self.home_real = os.path.realpath(self.home)
        self.fkeys = {fold(k) for k in self.keys}
        self.fhome = fold(self.home_real)
        self.targets = self.fkeys | {self.fhome}
        self.vars.setdefault("SCI_HOME", str(self.home))

    def child(self) -> Ctx:
        return Ctx(self.home, self.keys, self.cwd, dict(self.vars), self.depth + 1)

    # -- paths -------------------------------------------------------------
    def expand(self, word: str) -> str:
        def sub(m: re.Match) -> str:
            name = m.group(1) or m.group(2)
            return self.vars.get(name, m.group(0))

        return os.path.expanduser(os.path.expandvars(VAR_RE.sub(sub, word)))

    def resolve(self, word: str) -> str:
        return os.path.realpath(os.path.join(self.cwd, self.expand(word).replace("\x00", "")))

    def paths(self, word: str) -> list[str]:
        """Real paths a shell word can refer to, including glob matches and the
        value of an `opt=value` word (dd if=..., --file=...)."""
        candidates = [word]
        m = re.fullmatch(r"-{0,2}[A-Za-z][\w-]*=(.+)", word, re.S)
        if m:
            candidates.append(m.group(1))
        out: list[str] = []
        for cand in candidates:
            path = self.resolve(cand)
            out.append(path)
            if any(ch in cand for ch in "*?["):
                with contextlib.suppress(OSError, ValueError, re.error):
                    out += [os.path.realpath(p) for p in glob.glob(path)]
        return out

    def is_key(self, paths: list[str]) -> bool:
        return any(fold(p) in self.fkeys for p in paths)

    def is_home(self, paths: list[str]) -> bool:
        return any(fold(p) == self.fhome for p in paths)

    def covers(self, paths: list[str]) -> bool:
        """True when a path is a key, the key folder, or a folder containing one."""
        for p in paths:
            fp = fold(p)
            prefix = fp.rstrip(os.sep) + os.sep
            if any(t == fp or t.startswith(prefix) for t in self.targets):
                return True
        return False

    def patches_key(self, patch: str) -> bool:
        """True when a Codex patch adds, updates, moves or deletes a key."""
        return any(
            self.is_key([self.resolve(path.strip())]) for path in PATCH_PATH_RE.findall(patch)
        )

    # -- text --------------------------------------------------------------
    def home_mentions(self) -> list[str]:
        return [
            fold(m) for m in (str(self.home), self.home_real, "~/.sci", "$SCI_HOME", "${SCI_HOME}")
        ]

    def mentions(self, text: str) -> bool:
        """Raw-text test for commands that cannot be parsed."""
        t = fold(text)
        names = [fold(k) for k in self.keys] + [fold(os.path.basename(k)) for k in self.keys]
        return any(m in t for m in self.home_mentions() + names)

    def names_key_in_code(self, text: str) -> bool:
        """Catch a key inside interpreter code, such as python -c '...'."""
        for t in {fold(text), fold(self.expand(text))}:
            if any(k in t for k in self.fkeys):
                return True
            home_named = any(m in t for m in [*self.home_mentions(), ".sci", fold("SCI_HOME")])
            if home_named and (
                PEM_RE.search(t) or any(fold(os.path.basename(k)) in t for k in self.keys)
            ):
                return True
        return False


# -- parsing ---------------------------------------------------------------


def preprocess(command: str) -> tuple[str, list[str]]:
    """Remove comments, line continuations and heredoc bodies; turn unquoted
    newlines into `;`. Heredoc operators become placeholder words."""
    cmd = command.replace("\x00", "")
    out: list[str] = []
    bodies: list[str] = []
    pending: list[tuple[str, int]] = []
    i, n, quote = 0, len(cmd), None
    while i < n:
        c = cmd[i]
        if quote == "'":
            out.append(c)
            i += 1
            if c == "'":
                quote = None
            continue
        if quote == '"':
            if c == "\\" and i + 1 < n:
                out.append(cmd[i : i + 2])
                i += 2
                continue
            out.append(c)
            i += 1
            if c == '"':
                quote = None
            continue
        if c == "\\":
            if cmd.startswith("\n", i + 1):
                i += 2
            else:
                out.append(cmd[i : i + 2])
                i += 2
            continue
        if c in "'\"":
            quote = c
            out.append(c)
            i += 1
            continue
        last = out[-1][-1:] if out else ""
        if c == "#" and (not out or last in " \t;&|()"):
            j = cmd.find("\n", i)
            i = n if j < 0 else j
            continue
        if cmd.startswith("<<", i) and not cmd.startswith("<<<", i) and last != "<":
            m = HEREDOC_RE.match(cmd, i)
            if m:
                word = next(g for g in m.groups()[1:] if g is not None)
                pending.append((word, len(bodies)))
                bodies.append("")
                out.append(f" __SCI_HEREDOC_{len(bodies) - 1}__ ")
                i = m.end()
                continue
        if c == "\n":
            out.append(" ; ")
            i += 1
            for word, index in pending:
                start, lines, found = i, [], False
                while i < n:
                    j = cmd.find("\n", i)
                    end = n if j < 0 else j
                    line = cmd[i:end]
                    i = n if j < 0 else j + 1
                    if line.strip() == word:
                        found = True
                        break
                    lines.append(line)
                if not found:  # unterminated: parse the rest as commands
                    i = start
                    break
                bodies[index] = "\n".join(lines)
            pending = []
            continue
        out.append(c)
        i += 1
    return "".join(out), bodies


@dataclass
class Seg:
    words: list[tuple[str, bool]] = field(default_factory=list)  # (text, is_operator)
    parent: int | None = None  # segment whose $( ) or backticks contain this one
    pipe: bool = False  # stdin comes from the previous segment
    end: int = 0


def split(text: str) -> list[Seg]:
    lexer = shlex.shlex(text, posix=True, punctuation_chars=PUNCT)
    lexer.whitespace_split = True
    lexer.commenters = ""
    tokens = list(lexer)  # ValueError on unbalanced quotes
    segs = [Seg()]
    cur = 0
    stack: list[int | None] = []
    tick: int | None = None

    def new(parent: int | None, pipe: bool = False) -> int:
        segs.append(Seg(parent=parent, pipe=pipe))
        return len(segs) - 1

    for pos, tok in enumerate(tokens):
        if not tok or not set(tok) <= set(PUNCT):
            segs[cur].words.append((tok, False))
            segs[cur].end = pos
            continue
        for op in OPS_RE.findall(tok):
            seg = segs[cur]
            if op == "(":
                subst = False
                if seg.words and not seg.words[-1][1] and seg.words[-1][0].endswith("$"):
                    rest = seg.words[-1][0][:-1]
                    if rest:
                        seg.words[-1] = (rest, False)
                    else:
                        seg.words.pop()
                    subst = True
                elif seg.words and seg.words[-1][1] and seg.words[-1][0] in ("<", ">"):
                    seg.words.pop()  # process substitution <( ) / >( )
                    subst = True
                stack.append(cur if subst else None)
                cur = new(cur if subst else seg.parent)
            elif op == ")":
                back = stack.pop() if stack else None
                if back is not None:
                    segs[back].end = pos
                    cur = back
                else:
                    cur = new(seg.parent)
            elif op == "`":
                if tick is None:
                    tick = cur
                    cur = new(cur)
                else:
                    segs[tick].end = pos
                    cur, tick = tick, None
            elif set(op) <= set(";&|"):
                cur = new(seg.parent, pipe=op in ("|", "|&"))
                segs[cur].end = pos
            else:
                seg.words.append((op, True))
                seg.end = pos
    return list(segs)


# -- deciding --------------------------------------------------------------


def which_sci() -> str | None:
    found = shutil.which("sci")
    return os.path.realpath(found) if found else None


def skip_options(args: list[str], value_opts: set[str]) -> list[str]:
    i = 0
    while i < len(args) and args[i].startswith("-") and args[i] != "-":
        if args[i] == "--":
            return args[i + 1 :]
        if args[i] in value_opts:
            i += 1
        i += 1
    return args[i:]


def unwrap(words: list[str]) -> tuple[list[str], bool]:
    """Strip keywords, wrappers and uv/uvx launchers. Returns the command's
    words and whether a uvx --from (if any) names the sci package."""
    sci_from = True
    for _ in range(10):
        if not words:
            break
        head = os.path.basename(words[0])
        if words[0] in KEYWORDS:
            words = words[1:]
        elif head in WRAPPERS:
            rest = skip_options(words[1:], WRAPPER_VALUE_OPTS.get(head, set()))
            while head == "env" and rest and ASSIGN_RE.fullmatch(rest[0]):
                rest = rest[1:]
            if head == "timeout" and rest:
                rest = rest[1:]
            words = rest
        elif head in ("uv", "uvx"):
            if head == "uv":
                rest = skip_options(words[1:], UV_VALUE_OPTS)
                if rest[:1] == ["run"]:
                    rest = rest[1:]
                elif rest[:2] == ["tool", "run"]:
                    rest, head = rest[2:], "uvx"
                else:
                    break
            else:
                rest = words[1:]
            if head == "uvx":
                i = 0
                while i < len(rest) and rest[i].startswith("-") and rest[i] != "--":
                    opt, _, val = rest[i].partition("=")
                    if opt == "--from":
                        if not val and i + 1 < len(rest):
                            val = rest[i + 1]
                            i += 1
                        sci_from = sci_from and bool(SCI_PACKAGE_RE.fullmatch(val))
                    elif opt in UV_VALUE_OPTS and not val:
                        i += 1
                    i += 1
                rest = rest[i:]
                if rest[:1] == ["--"]:
                    rest = rest[1:]
            else:
                rest = skip_options(rest, UV_VALUE_OPTS)
            words = rest
        else:
            break
    return words, sci_from


def is_sci(words: list[str], sci_from: bool, ctx: Ctx) -> bool:
    if not words or not sci_from:
        return False
    prog, args = words[0], words[1:]
    if prog == "sci":
        return True
    if "/" in prog or os.sep in prog:
        real = which_sci()
        return real is not None and fold(ctx.resolve(prog)) == fold(real)
    return bool(PYTHON_RE.fullmatch(prog)) and args[:2] == ["-m", "pysci"]


def short_flags(args: list[str]) -> str:
    return "".join(a[1:] for a in args if a.startswith("-") and not a.startswith("--"))


def grep_split(base: str, args: list[str]) -> tuple[bool, list[str], list[str]]:
    """For grep-like programs: (recursive, operands, words to check as files)."""
    value_opts = GREP_VALUE_OPTS if base in GREPS else RG_VALUE_OPTS
    recursive = base in ALWAYS_RECURSIVE
    pattern_given = base in ("ag", "rg") and ("-g" in args or "--files" in args)
    positionals: list[str] = []
    checked: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            positionals += args[i + 1 :]
            break
        if a.startswith("--"):
            opt, eq, val = a.partition("=")
            if opt in ("--recursive", "--dereference-recursive"):
                recursive = True
            if opt in ("--regexp", "--file"):
                pattern_given = True
            if opt == "--directories" and (val or (args[i + 1 : i + 2] or [""])[0]) == "recurse":
                recursive = True
            if opt in value_opts and not eq and i + 1 < len(args):
                if opt != "--regexp":
                    checked.append(args[i + 1])
                i += 1
            elif val and opt != "--regexp":
                checked.append(val)
        elif a.startswith("-") and len(a) > 1:
            for j, ch in enumerate(a[1:], start=1):
                if base in GREPS and ch in "rR":
                    recursive = True
                if "-" + ch in value_opts:
                    if ch in "ef":
                        pattern_given = True
                    value = a[j + 1 :]
                    if not value and i + 1 < len(args):
                        value = args[i + 1]
                        i += 1
                    if ch == "d" and base in GREPS and value == "recurse":
                        recursive = True
                    if ch != "e":
                        checked.append(value)
                    break
        else:
            positionals.append(a)
        i += 1
    if not pattern_given and positionals:
        positionals = positionals[1:]  # the pattern is text, not a file
    checked += positionals
    operands = positionals or (["."] if recursive else [])
    return recursive, operands, checked


def recursive_reader(base: str, args: list[str]) -> tuple[bool, list[str]] | None:
    """(recursive, operands) for archivers and copiers, None for other programs."""
    positionals = [a for a in args if not a.startswith("-")]
    flags = short_flags(args)
    if base == "cp":
        return bool(
            set(flags) & set("rRa") or {"--recursive", "--archive"} & set(args)
        ), positionals
    if base == "rsync":
        return True, positionals
    if base == "tar":
        mode = (args[0] if args and not args[0].startswith("-") else "") + flags
        creating = bool(set(mode) & set("cru")) or bool(
            {"--create", "--append", "--update"} & {a.partition("=")[0] for a in args}
        )
        return creating, positionals
    if base == "zip":
        return bool(
            set(flags) & set("rR") or {"--recurse-paths", "--recurse-patterns"} & set(args)
        ), positionals
    if base == "scp":
        return "r" in flags, positionals
    return None


def code_strings(base: str, args: list[str]) -> list[str] | None:
    """Shell code passed with -c (bash -c '...'), or None if there is none."""
    for i, a in enumerate(args):
        if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", a) and not a.startswith("--"):
            return args[i + 1 : i + 2]
        if not a.startswith("-") and not a.startswith("+"):
            return None
    return None


@dataclass
class Verdict:
    reason: str | None = None
    named: bool = False  # mentions a key or the key folder
    reader: bool = False  # would read files it is given


def deny(reason: str) -> Verdict:
    return Verdict(reason=reason, named=True)


def check_segment(
    seg: Seg,
    ctx: Ctx,
    child_named: bool,
    piped_named: bool,
    piped_bodies: list[str],
    bodies: list[str],
) -> Verdict:
    """Judge one simple command."""
    plain: list[str] = []
    redirects: list[tuple[str, str]] = []
    my_bodies: list[str] = []
    words = seg.words
    i = 0
    while i < len(words):
        text, is_op = words[i]
        if is_op:
            target = ""
            if i + 1 < len(words) and not words[i + 1][1]:
                target = words[i + 1][0]
                i += 1
            redirects.append((text, target))
        else:
            m = PLACEHOLDER_RE.fullmatch(text)
            if m:
                my_bodies.append(bodies[int(m.group(1))])
            else:
                plain.append(text)
        i += 1

    # Command substitutions kept inside one word, such as "$(cat key)".
    for text in plain + [t for _, t in redirects]:
        for m in SUBST_RE.finditer(text):
            inner = analyze(m.group(1) if m.group(1) is not None else m.group(2), ctx.child())
            if inner.reason:
                return inner
            child_named = child_named or inner.named

    herestrings = [t for op, t in redirects if op == "<<<"]
    stdin_texts = my_bodies + herestrings + (piped_bodies if seg.pipe else [])

    # Leading NAME=value assignments.
    while plain and (assignment := ASSIGN_RE.fullmatch(plain[0])):
        name, value = assignment.groups()
        if child_named and (value == "" or "$(" in value or "`" in value):
            ctx.vars[name] = sorted(ctx.keys)[0]  # NAME=$(ls ~/.sci/*.pem)
        else:
            ctx.vars[name] = ctx.expand(value)
        plain = plain[1:]

    words_, sci_from = unwrap(plain)
    sci = is_sci(words_, sci_from, ctx)
    base = os.path.basename(words_[0]) if words_ else ""
    args = words_[1:]

    for op, target in redirects:
        if op == "<<<" or not target:
            continue
        paths = ctx.paths(target)
        if "<" in op and ctx.is_key(paths):
            return deny(f"`{base or op}` would read the SCI private key through `{op}`")
        if ">" in op and "<" not in op and ctx.is_key(paths) and not sci:
            return deny(f"`{base or op}` would overwrite the SCI private key")

    if not words_:
        return Verdict(named=child_named)
    if sci:
        return Verdict()

    if base in ("cd", "pushd"):
        target = next((a for a in args if not a.startswith("-")), None)
        ctx.cwd = ctx.resolve(target) if target else os.path.expanduser("~")
        return Verdict()
    if base in ("export", "declare", "typeset", "local", "readonly"):
        for a in args:
            m = ASSIGN_RE.fullmatch(a)
            if m:
                ctx.vars[m.group(1)] = ctx.expand(m.group(2))
        return Verdict()

    def named(ws: list[str]) -> bool:
        return any(ctx.is_key(p) or ctx.is_home(p) for p in map(ctx.paths, ws))

    def generic(ws: list[str], verdict_named: bool = False) -> Verdict:
        for w in ws:
            paths = ctx.paths(w)
            if ctx.is_key(paths):
                return deny(f"`{base}` would read the SCI private key")
            if ctx.is_home(paths):
                return deny(f"`{base}` would read the SCI key folder {ctx.home}")
        if child_named:
            return deny(f"a command substitution passes the SCI private key to `{base}`")
        return Verdict(named=verdict_named, reader=True)

    def recursive(operands: list[str]) -> Verdict | None:
        for w in operands:
            if ctx.covers(ctx.paths(w)):
                return deny(
                    f"`{base}` on {w} would also read the SCI key folder {ctx.home}; "
                    "use a narrower path that does not contain it"
                )
        return None

    if base == "xargs":
        inner = skip_options(
            args,
            {
                "-I",
                "-i",
                "-n",
                "-P",
                "-L",
                "-l",
                "-d",
                "-E",
                "-e",
                "-s",
                "-a",
                "--arg-file",
                "--delimiter",
                "--max-args",
                "--max-procs",
                "--replace",
            },
        )
        for opt in ("-a", "--arg-file"):
            if opt in args and args.index(opt) + 1 < len(args):
                v = generic([args[args.index(opt) + 1]])
                if v.reason:
                    return v
        inner_words, inner_from = unwrap(inner)
        inner_base = os.path.basename(inner_words[0]) if inner_words else "echo"
        if (
            piped_named
            and not is_sci(inner_words, inner_from, ctx)
            and inner_base not in TEXT | METADATA
        ):
            return deny(f"`xargs {inner_base}` would read the SCI private key listed before it")
        return check_segment(
            Seg(words=[(w, False) for w in inner], pipe=seg.pipe),
            ctx,
            child_named,
            piped_named,
            piped_bodies,
            bodies,
        )

    if base in TEXT:
        return Verdict(named=named(args) or child_named)
    if base == "find":
        starts = []
        for a in skip_options(args, set()) if args[:1] and args[0] in ("-H", "-L", "-P") else args:
            if a.startswith(("-", "(", "!", ")")):
                break
            starts.append(a)
        if set(args) & FIND_EXEC:
            return recursive(starts or ["."]) or generic(args)
        list_named = named(args) or child_named
        if not list_named and ctx.covers([ctx.resolve(s) for s in starts or ["."]]):
            patterns = [
                args[k + 1]
                for k, a in enumerate(args[:-1])
                if a in ("-name", "-iname", "-path", "-ipath", "-wholename")
            ]
            names = [os.path.basename(k) for k in ctx.keys]
            list_named = not patterns or any(
                fnmatch.fnmatch(n, os.path.basename(p)) for p in patterns for n in names
            )
        return Verdict(named=list_named)
    if base in METADATA:
        return Verdict(named=named(args) or child_named)

    if base in SHELLS:
        code = code_strings(base, args)
        for text in (code or []) + stdin_texts:
            v = analyze(text, ctx.child())
            if v.reason:
                return v
        rest = [a for a in args if a not in (code or [])]
        return generic(rest)
    if base == "eval":
        return analyze(" ".join(args), ctx.child())
    if base in PATCH_COMMANDS:
        if any(ctx.patches_key(text) for text in args + stdin_texts):
            return deny(PATCH_REASON)
        return generic(args)
    if base in CODE or PYTHON_RE.fullmatch(base):
        for text in args + stdin_texts:
            if ctx.names_key_in_code(text):
                return deny(f"`{base}` code would open the SCI private key")
        return generic(args)

    if base in GREPS | ALWAYS_RECURSIVE:
        is_rec, operands, checked = grep_split(base, args)
        return (recursive(operands) if is_rec else None) or generic(checked)
    rr = recursive_reader(base, args)
    if rr is not None:
        is_rec, operands = rr
        return (recursive(operands) if is_rec else None) or generic(args)
    if base == "git":
        kept, skip = [], False
        for a in args:
            if skip:
                skip = False
            elif a in ("-m", "--message"):
                skip = True
            elif not a.startswith(("--message=", "-m")):
                kept.append(a)
        return generic(kept)
    return generic(args)


def analyze(command: str, ctx: Ctx) -> Verdict:
    if ctx.depth > 8:
        return deny("the command nests too deeply to check") if ctx.mentions(command) else Verdict()
    text, bodies = preprocess(command)
    try:
        segs = split(text)
    except ValueError:  # still unbalanced quotes: judge the raw text
        if ctx.mentions(text):
            return deny("the command could not be parsed and it names the SCI key folder or key")
        return Verdict()
    order = sorted(range(len(segs)), key=lambda k: (segs[k].end, k))
    verdicts: dict[int, Verdict] = {}
    piped_named, piped_bodies = False, []
    any_named = False
    for k in order:
        seg = segs[k]
        if not seg.pipe:
            piped_named, piped_bodies = False, []
        child_named = any(
            verdicts.get(c, Verdict()).named for c in range(len(segs)) if segs[c].parent == k
        )
        v = check_segment(seg, ctx, child_named, piped_named, piped_bodies, bodies)
        if v.reason:
            return v
        fed = [
            bodies[int(m.group(1))]
            for w, op in seg.words
            if not op
            for m in [PLACEHOLDER_RE.fullmatch(w)]
            if m
        ]
        verdicts[k] = v
        piped_named = piped_named or v.named
        piped_bodies = piped_bodies + fed
        any_named = any_named or v.named
    return Verdict(named=any_named)


def check(event: object) -> str | None:
    if not isinstance(event, dict):
        raise TypeError("event is not an object")
    tool = event.get("tool_name", "")
    data = event.get("tool_input")
    data = {} if data is None else data
    cwd = event.get("cwd") or os.getcwd()
    if not isinstance(tool, str) or not isinstance(data, dict) or not isinstance(cwd, str):
        raise TypeError("unexpected event shape")
    home = sci_home()
    ctx = Ctx(home, protected_keys(home), cwd)
    if tool in FILE_TOOLS:
        path = data.get("file_path") or data.get("notebook_path")
        if isinstance(path, str) and ctx.is_key([ctx.resolve(path)]):
            return "this file is the SCI private signing key"
    elif tool in SEARCH_TOOLS:
        path = data.get("path")
        target = path if isinstance(path, str) and path else cwd
        if ctx.covers([ctx.resolve(target)]):
            return (
                f"searching {target} would include the SCI key folder {home} (Grep searches "
                "hidden folders); pass a narrower path that does not contain it"
            )
    elif tool == "Bash":
        command = data.get("command")
        if isinstance(command, str):
            return analyze(command, ctx).reason
    elif tool == PATCH_TOOL:
        patch = data.get("command")
        if isinstance(patch, str) and ctx.patches_key(patch):
            return PATCH_REASON
    return None


def fallback(raw: str) -> str | None:
    """Judge raw input the hook could not handle: refuse if it mentions the key."""
    words = [".sci", "SCI_HOME"]
    try:
        home = sci_home()
        words += [str(home), os.path.realpath(home)]
        words += [os.path.basename(k) for k in protected_keys(home)]
    except Exception:
        words.append("key.pem")
    text = fold(raw.replace("\\/", "/"))
    if any(fold(w) in text for w in words if w):
        return "the hook could not check this call and it mentions the SCI key folder or key"
    return None


def decide(raw: str) -> str | None:
    try:
        event = json.loads(raw)
    except ValueError:
        return fallback(raw)
    try:
        return check(event)
    except Exception:
        return fallback(raw)


def main() -> int:
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", "replace")
    except Exception:
        return 0
    try:
        reason = decide(raw)
    except Exception:
        reason = "the hook failed" if ".sci" in raw or "SCI_HOME" in raw else None
    if reason:
        # Printing can fail on a closed pipe; the hook must still exit cleanly.
        with contextlib.suppress(Exception):
            json.dump(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": (
                            f"Blocked by the sci plugin: {reason}. The sci CLI reads the "
                            "key itself when signing or voting; never read, copy or print it."
                        ),
                    }
                },
                sys.stdout,
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
