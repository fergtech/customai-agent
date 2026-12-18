"""Terminal presentation for CitinetAI.

Everything here is presentation only. On a real terminal (and with `rich` installed) output is styled: rendered
markdown under a CitinetAI label, user input in its own color, dimmed tool
calls, a spinner while the model works, bordered panels for diffs and approval prompts. When stdout is piped or
redirected (tests, drive.py, CI), when `rich` is missing, or when CITINETAI_PLAIN=1 / NO_COLOR is set, every function
prints the exact plain text the CLI always printed, so scripts that parse it keep working.
"""
import contextlib
import os
import sys

try:
    from rich.console import Console
    from rich.markdown import Markdown
    from rich.padding import Padding
    from rich.panel import Panel
    from rich.syntax import Syntax
    from rich.text import Text
    _HAVE_RICH = True
except ImportError:  # pragma: no cover - rich is optional
    _HAVE_RICH = False


def _want_rich() -> bool:
    if not _HAVE_RICH or os.environ.get("CITINETAI_PLAIN") or os.environ.get("NO_COLOR"):
        return False
    try:
        return sys.stdout.isatty()
    except Exception:
        return False


BRAND_COLOR = "#2dd4bf"  # CitinetAI (teal)
USER_COLOR = "#fbbf24"   # what the user types (amber)

FANCY = _want_rich()
_STATUS = {"on": False}
console = Console(highlight=False) if FANCY else None


def reply(text: str) -> None:
    """The model's answer. Markdown is rendered and wrapped at word boundaries on a terminal."""
    if FANCY:
        console.print()
        console.print(Text("◆ CitinetAI", style=f"bold {BRAND_COLOR}"))
        console.print(Padding(Markdown(text), (0, 0, 0, 2)))
        console.print()
    else:
        print("\n" + text + "\n")


def tool(text: str) -> None:
    """A tool the agent (or a slash command) is running. Dimmed on a terminal so it stays behind both voices."""
    if FANCY:
        console.print(Text(f"  ⚙ {text.removeprefix('Calling tool: ')}", style="dim"))
    else:
        print(f"🛠️  {text}")


@contextlib.contextmanager
def thinking(label: str = "Thinking..."):
    """Spinner while waiting for the model. Never used around anything that prompts the user.
    Re-entrant: rich allows only one live display, so a spinner opened inside another one does nothing."""
    if FANCY and not _STATUS["on"]:
        _STATUS["on"] = True
        try:
            with console.status(f"[dim]{label}[/dim]", spinner="dots"):
                yield
        finally:
            _STATUS["on"] = False
    else:
        yield


def diff(title: str, diff_text: str) -> None:
    """A unified diff. Colored and boxed on a terminal."""
    if FANCY:
        console.print()
        console.print(Panel(Syntax(diff_text, "diff", theme="ansi_dark", word_wrap=True),
                            title=title, title_align="left", border_style="cyan"))
    else:
        print(f"\n>>> {title}:")
        print(diff_text)


def warn_panel(title: str, lines: list) -> None:
    """A boxed warning for actions that need approval (PowerShell, browser). `lines` are plain strings."""
    if FANCY:
        body = Text()
        for i, line in enumerate(lines):
            if i:
                body.append("\n")
            body.append(line.strip())
        console.print()
        console.print(Panel(body, title=f"⚠️  {title}", title_align="left", border_style="yellow"))
    else:
        print(f"\n⚠️  {title}")
        for line in lines:
            print(line)


def note(text: str) -> None:
    """A short status line."""
    if FANCY:
        console.print(Text(text, style="dim"))
    else:
        print(text)


# ----------------------------------------------------------------------------------------------- input line
try:
    from prompt_toolkit import PromptSession
    from prompt_toolkit.completion import Completer, Completion
    from prompt_toolkit.history import FileHistory, InMemoryHistory
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.lexers import SimpleLexer
    from prompt_toolkit.styles import Style
    _HAVE_PT = True
except ImportError:  # pragma: no cover - prompt_toolkit is optional
    _HAVE_PT = False

SLASH_COMMANDS = {
    "/paste": "ask about the image on your clipboard",
    "/browse": "open a URL in Chrome: /browse <url> [search text]",
}
HINT = "Enter send · Alt+Enter new line · Alt+V paste image · Tab complete · Ctrl+D quit"


def _history_path() -> str:
    return os.environ.get("CITINETAI_HISTORY") or os.path.join(os.path.expanduser("~"), ".citinetai_history")


def _want_fancy_input() -> bool:
    if not _HAVE_PT or os.environ.get("CITINETAI_PLAIN") or os.environ.get("NO_COLOR"):
        return False
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except Exception:
        return False


if _HAVE_PT:
    class _SlashCompleter(Completer):
        """Complete slash commands (only at the start of the line, before any space)."""

        def get_completions(self, document, complete_event):
            text = document.text_before_cursor
            if not text.startswith("/") or " " in text or "\n" in text:
                return
            for cmd, meta in SLASH_COMMANDS.items():
                if cmd.startswith(text.lower()):
                    yield Completion(cmd, start_position=-len(text), display_meta=meta)


class InputReader:
    """The input prompt: a colored `you ❯ ` with prompt_toolkit, `>> ` otherwise. `read()` returns (text, [clipboard image paths attached with Alt+V / Ctrl+V]).

    On a real terminal with prompt_toolkit: persistent history (up/down, Ctrl+R), slash-command completion, multi-line
    input (Alt+Enter or Ctrl+J for a new line; pasted multi-line text stays one message) and image paste. Otherwise it is
    plain `input()` and never returns attachments, so piped scripts behave exactly as before.
    Ctrl+D raises EOFError (quit); Ctrl+C raises KeyboardInterrupt (cancel the line).
    """

    def __init__(self, grab_image, fancy=None, input=None, output=None, history=None):
        self.attachments = []
        self.session = None
        if fancy is None:
            fancy = _want_fancy_input()
        if not (fancy and _HAVE_PT):
            return
        kb = KeyBindings()

        @kb.add("enter")
        def _submit(event):
            event.current_buffer.validate_and_handle()

        @kb.add("escape", "enter")
        @kb.add("c-j")
        def _newline(event):
            event.current_buffer.insert_text("\n")

        @kb.add("escape", "v")
        @kb.add("c-v")
        def _attach(event):
            path = grab_image()
            if path:
                self.attachments.append(path)
            event.app.invalidate()

        @kb.add("escape", "x")
        def _clear(event):
            self.attachments.clear()
            event.app.invalidate()

        if history is None:
            history = InMemoryHistory() if os.environ.get("CITINETAI_NO_HISTORY") else FileHistory(_history_path())
        self.session = PromptSession(
            history=history, completer=_SlashCompleter(), complete_while_typing=True, multiline=True,
            key_bindings=kb, bottom_toolbar=self._toolbar, prompt_continuation=lambda w, n, s: " " * w,
            # the lexer colors only the typed text; a "" style rule would also repaint the toolbar and menus
            lexer=SimpleLexer("class:user-input"),
            style=Style.from_dict({"prompt": f"bold {USER_COLOR}", "user-input": USER_COLOR}),
            input=input, output=output)

    def _toolbar(self):
        if self.attachments:
            n = len(self.attachments)
            return f" 📎 {n} image{'s' if n != 1 else ''} attached - Alt+X removes · Enter send"
        return " " + HINT

    def read(self, prompt: str = ">> "):
        if self.session is None:
            return input(prompt).strip(), []
        try:
            # in_thread: the prompt gets its own event loop. Playwright's sync API (kept alive after the first
            # /browse or browse_web) leaves an asyncio loop running in the main thread, and prompt_toolkit's own
            # asyncio.run() would then crash with "cannot be called from a running event loop".
            text = self.session.prompt([("class:prompt", "you ❯ ")], in_thread=True)
        except (EOFError, KeyboardInterrupt):
            self.attachments.clear()
            raise
        attached, self.attachments = list(self.attachments), []
        return text.strip(), attached


def question_panel(question: str) -> None:
    """The agent needs information it was not given and is asking the user instead of guessing."""
    if FANCY:
        console.print()
        console.print(Panel(Text(question.strip()), title="❓ CitinetAI needs your input", title_align="left", border_style="cyan"))
    else:
        print("\n❓ CitinetAI needs your input:")
        print("    " + question.strip())
