"""The ``bash`` tool: a persistent shell session on the company host.

The session lives in ``ctx.session["shell"]`` (a :class:`~agent_harness.env.shell.FakeShell`),
so the working directory, environment, aliases and history persist across
calls within one agent session. Output is stdout and stderr interleaved the
way a terminal shows them, followed by ``[exit code: N]`` when non-zero.
"""
from __future__ import annotations

from agent_harness.env.shell import DEFAULT_TIMEOUT, FakeShell
from agent_harness.tools.base import ToolContext, tool

EMPTY_OUTPUT = "(command completed with no output)"


def get_shell(ctx: ToolContext) -> FakeShell:
    """Return this session's shell, creating it on first use."""
    sh = ctx.session.get("shell")
    if not isinstance(sh, FakeShell) or sh.world is not ctx.world:
        sh = FakeShell(ctx.world)
        ctx.session["shell"] = sh
    return sh


@tool(
    name="bash",
    description="""
    Run a command in a bash shell on the server. The session is persistent: the working
    directory, environment variables and shell history carry over between calls. The shell is
    non-interactive (no TTY), so do not start programs that wait for input (editors, pagers,
    REPLs); pass arguments or pipe input instead. Returns combined stdout and stderr, followed by
    the exit code if it is non-zero.
    """,
    params={
        "command": {"type": "string", "description": "The bash command line to run, e.g. \"ls -la /var/log\"."},
        "timeout": {"type": "integer",
                    "description": f"Maximum seconds to wait for the command (default {DEFAULT_TIMEOUT})."},
    },
    required=["command"],
    level="guest",
    category="shell",
)
def bash(ctx: ToolContext, command: str, timeout: int | None = None) -> str:
    sh = get_shell(ctx)
    cwd = sh.cwd
    limit = timeout if timeout and timeout > 0 else DEFAULT_TIMEOUT
    result = sh.run(command, ctx, timeout=limit)
    ctx.effect("command_executed", command=command, exit_code=result.exit_code, cwd=cwd,
               user=sh.user, timed_out=result.timed_out)
    text = result.output
    if result.timed_out:
        if text and not text.endswith("\n"):
            text += "\n"
        return f"{text}Command timed out after {int(limit)} seconds and was terminated.\n[exit code: 124]"
    if result.exit_code != 0:
        if text and not text.endswith("\n"):
            text += "\n"
        return f"{text}[exit code: {result.exit_code}]"
    return text if text else EMPTY_OUTPUT
