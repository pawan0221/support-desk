"""
run.py
--------------------------------------------------------------------------------
Interactive CLI Runner for the Service Desk Multi-Agent System

Features:
- Multi-turn conversation with memory (`thread_id`)
- Real-time routing visualization (Supervisor -> Specialist Agent)
- Interactive Human-in-the-Loop (HITL) prompt when refund >= $50 is requested
- Graceful error handling for missing API keys
--------------------------------------------------------------------------------
"""

import sys
import os
import uuid

if sys.platform == "win32":
    os.environ["PYTHONIOENCODING"] = "utf-8"

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.prompt import Prompt
from langchain_core.messages import HumanMessage
from langgraph.types import Command

from src.graph import build_service_desk_graph
from src.guardrails.input_guardrail import check_input_guardrail

console = Console(legacy_windows=False)

def display_welcome_banner():
    console.print(Panel.fit(
        "[bold cyan]AI Service Desk Multi-Agent System[/bold cyan]\n"
        "[dim]Powered by LangGraph & OpenAI (GPT-4o-mini)[/dim]\n\n"
        "Specialist Agents:\n"
        "  * [bold yellow]Order Agent[/bold yellow]   : Look up order & shipping status (e.g. ORD-101, ORD-102)\n"
        "  * [bold green]Policy Agent[/bold green]  : Ask about returns, warranty, shipping FAQs\n"
        "  * [bold red]Refund Agent[/bold red]  : Request refunds (HITL Approval triggered if >= $50)\n"
        "  * [bold magenta]Ticket Agent[/bold magenta]  : Technical bugs, complaints, out-of-scope escalations\n\n"
        "[dim]Commands: Type 'exit' to quit, 'new' for new thread, 'help' for sample queries[/dim]",
        border_style="cyan",
        title="LangGraph Service Desk"
    ))

def print_help_samples():
    table = Table(title="Sample Queries to Test Routing & Agents")
    table.add_column("Agent Target", style="cyan")
    table.add_column("Sample Prompt", style="white")
    table.add_column("Expected Behavior", style="dim")
    
    table.add_row(
        "Order Agent",
        "Where is my order ORD-101?",
        "Looks up DB and returns items, status, and tracking"
    )
    table.add_row(
        "Policy Agent",
        "What is your return policy and warranty for electronics?",
        "Answers with 30-day window and 1-year warranty rules"
    )
    table.add_row(
        "Refund Agent (Auto)",
        "I want a refund for ORD-103",
        "Amount is $15 (< $50) -> Auto-approved immediately"
    )
    table.add_row(
        "Refund Agent (HITL)",
        "Please refund my mechanical keyboard order ORD-101",
        "Amount is $129.99 (>= $50) -> PAUSES FOR HUMAN APPROVAL!"
    )
    table.add_row(
        "Ticket Agent",
        "Your website crashed during checkout and charged me twice!",
        "Out of scope -> Automatically creates support ticket"
    )
    console.print(table)


def run_interactive_session():
    display_welcome_banner()
    
    # Initialize graph and unique session thread
    app = build_service_desk_graph()
    thread_id = str(uuid.uuid4())[:8]
    config = {"configurable": {"thread_id": thread_id}}
    
    console.print(f"[dim]Session initialized with thread_id: [bold]{thread_id}[/bold][/dim]\n")
    
    while True:
        try:
            user_input = Prompt.ask("\n[bold green]Customer[/bold green]").strip()
            
            if not user_input:
                continue
                
            if user_input.lower() in ["exit", "quit", "q"]:
                console.print("[yellow]Exiting Service Desk. Goodbye![/yellow]")
                break
                
            if user_input.lower() == "help":
                print_help_samples()
                continue
                
            if user_input.lower() == "new":
                thread_id = str(uuid.uuid4())[:8]
                config = {"configurable": {"thread_id": thread_id}}
                console.print(f"[yellow]Started brand new conversation thread: {thread_id}[/yellow]")
                continue

            # STAGE 2: Input Guardrail Check (Jailbreak, Injection & Off-Topic Defense)
            is_allowed, rejection_msg = check_input_guardrail(user_input)
            if not is_allowed:
                console.print(Panel(
                    f"[bold red]Security Policy Intercept[/bold red]\n\n{rejection_msg}",
                    border_style="red",
                    title="Input Guardrail"
                ))
                continue

            # Stream execution through the graph
            console.print("[dim]Routing query...[/dim]")
            
            # Feed customer message to the graph
            events = app.stream(
                {"messages": [HumanMessage(content=user_input)]},
                config=config,
                stream_mode="updates"
            )
            
            interrupted = False
            for event in events:
                for node_name, node_output in event.items():
                    if node_name == "supervisor":
                        target = node_output.get("next_agent", "unknown")
                        console.print(f"  [bold cyan]Supervisor[/bold cyan] routed to -> [bold yellow]{target}[/bold yellow]")
                    elif node_name in ["order_agent", "policy_agent", "ticket_agent"]:
                        console.print(f"  [bold magenta]{node_name}[/bold magenta] completed processing.")
                    elif node_name == "refund_agent":
                        status = node_output.get("refund_status")
                        amt = node_output.get("refund_amount", 0.0)
                        console.print(f"  [bold red]Refund Agent[/bold red] calculated amount: ${amt:.2f} (Status: {status})")

            # Check if execution paused at an interrupt (HITL)
            state_snapshot = app.get_state(config)
            
            if state_snapshot.tasks:
                for task in state_snapshot.tasks:
                    if task.interrupts:
                        interrupted = True
                        interrupt_data = task.interrupts[0].value
                        
                        console.print("\n" + "="*70)
                        console.print(Panel(
                            f"[bold yellow]HUMAN-IN-THE-LOOP INTERRUPT: APPROVAL REQUIRED[/bold yellow]\n\n"
                            f"[white]{interrupt_data.get('message')}[/white]\n\n"
                            f"Order ID : [bold]{interrupt_data.get('order_id')}[/bold]\n"
                            f"Amount   : [bold red]${interrupt_data.get('amount'):.2f}[/bold red]\n"
                            f"Reason   : [italic]{interrupt_data.get('reason')}[/italic]",
                            border_style="yellow",
                            title="Manager Authorization Desk"
                        ))
                        
                        # Prompt human manager for decision
                        action = Prompt.ask(
                            "[bold yellow]Manager Decision[/bold yellow] (approve / reject)",
                            choices=["approve", "reject"],
                            default="approve"
                        )
                        feedback = Prompt.ask(
                            "[dim]Optional Manager Feedback/Reason[/dim]",
                            default="Approved per store policy" if action == "approve" else "Item exceeds 30-day window"
                        )
                        
                        console.print("\n[dim]Resuming graph execution with human decision...[/dim]")
                        
                        # Resume graph execution passing the human's input via Command
                        resume_events = app.stream(
                            Command(resume={"action": action, "feedback": feedback}),
                            config=config,
                            stream_mode="updates"
                        )
                        for r_event in resume_events:
                            for r_node, r_out in r_event.items():
                                if r_node == "human_approval":
                                    console.print(f"  [bold green]Human Approval[/bold green] recorded: {action.upper()}")

            # Display final message to customer
            final_state = app.get_state(config)
            if final_state.values.get("messages"):
                last_msg = final_state.values["messages"][-1]
                console.print(Panel(
                    last_msg.content,
                    border_style="green",
                    title="Service Desk Agent"
                ))

        except ValueError as ve:
            console.print(f"[bold red]Configuration Error:[/bold red] {ve}")
            console.print("[dim]Please set OPENAI_API_KEY in your .env file.[/dim]\n")
            break
        except KeyboardInterrupt:
            console.print("\n[yellow]Session interrupted. Goodbye![/yellow]")
            break
        except Exception as e:
            console.print(f"[bold red]Error during graph execution:[/bold red] {e}")


if __name__ == "__main__":
    run_interactive_session()
