"""Interactive CLI for the SRE Sidekick — the interface you demo."""
from __future__ import annotations

import argparse
import asyncio

from rich.console import Console
from rich.panel import Panel

from .agent import Agent
from .config import config
from .llm import LLM
from .mcp_client import SigNozMCP
from .telemetry import setup_telemetry, shutdown

console = Console()


def _emit(kind: str, message: str) -> None:
    styles = {
        "tool": ("[cyan]→ tool[/cyan]", "cyan"),
        "propose": ("[yellow]⚠ proposed write[/yellow]", "yellow"),
        "declined": ("[red]✗ declined[/red]", "red"),
    }
    label, _ = styles.get(kind, (kind, "white"))
    console.print(f"  {label}: [dim]{message}[/dim]")


async def _confirm(tool_name: str, args: dict) -> bool:
    console.print(
        f"  [yellow bold]Approve write?[/yellow bold] [white]{tool_name}[/white] "
        f"[dim]{args}[/dim] [yellow](y/n)[/yellow]"
    )
    try:
        answer = await asyncio.to_thread(input, "  > ")
    except EOFError:
        return False  # no input available -> safe default: do not write
    return answer.strip().lower() in ("y", "yes")


async def run_repl(auto: bool, one_shot: str | None) -> None:
    setup_telemetry()
    console.print(
        Panel.fit(
            "[bold]SRE Sidekick[/bold] — ask about your SigNoz telemetry in plain English.\n"
            f"[dim]LLM: {config.llm_provider}/{LLM().model}  |  "
            f"SigNoz: {config.signoz_url}  |  auto-write: {auto}[/dim]",
            border_style="green",
        )
    )

    mcp = SigNozMCP()
    console.print("[dim]Connecting to SigNoz MCP server…[/dim]")
    await mcp.connect()
    console.print(f"[green]✓[/green] Connected. {len(mcp.tools)} SigNoz tools available.\n")

    llm = LLM()
    agent = Agent(llm, mcp, auto=auto, emit=_emit, confirm=_confirm)

    async def handle(query: str) -> None:
        console.print(f"[bold blue]You:[/bold blue] {query}")
        answer = await agent.run(query)
        console.print(Panel(answer, title="SRE Sidekick", border_style="blue"))
        console.print(
            f"[dim]tokens: {agent.total_tokens}  |  est. cost: "
            f"${agent.total_cost:.6f}  |  traces → SigNoz[/dim]\n"
        )

    try:
        if one_shot:
            await handle(one_shot)
        else:
            console.print("[dim]Type a question, or 'exit' to quit.[/dim]\n")
            while True:
                query = await asyncio.to_thread(input, "You > ")
                if query.strip().lower() in ("exit", "quit", "q"):
                    break
                if query.strip():
                    await handle(query)
    finally:
        await mcp.close()
        shutdown()
        console.print("[dim]Flushed telemetry to SigNoz. Bye![/dim]")


def main() -> None:
    parser = argparse.ArgumentParser(description="SRE Sidekick — SigNoz AI agent")
    parser.add_argument("query", nargs="?", help="One-shot question (otherwise interactive)")
    parser.add_argument(
        "--auto", action="store_true", help="Skip confirmation for write actions"
    )
    args = parser.parse_args()
    asyncio.run(run_repl(auto=args.auto, one_shot=args.query))


if __name__ == "__main__":
    main()
