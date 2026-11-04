"""
init_database.py
--------------------------------------------------------------------------------
Initializes PostgreSQL database tables and seeds sample data.
Run this script after starting the Docker Postgres container.
--------------------------------------------------------------------------------
"""

import sys
import os

# Ensure UTF-8 output on Windows
if sys.platform == "win32":
    os.environ["PYTHONIOENCODING"] = "utf-8"

from rich.console import Console
from rich.table import Table

from src.database import init_db, get_db, Order, Customer, SupportTicket

console = Console(legacy_windows=False)

def main():
    console.print("[bold cyan]Initializing PostgreSQL Database for Service Desk...[/bold cyan]")
    try:
        init_db()
        console.print("[bold green][OK] Tables created and verified![/bold green]\n")
        
        # Query and display current orders
        with get_db() as session:
            orders = session.query(Order).all()
            table = Table(title="Live PostgreSQL Orders Table")
            table.add_column("Order ID", style="cyan")
            table.add_column("Customer ID", style="white")
            table.add_column("Status", style="yellow")
            table.add_column("Total ($)", style="green")
            table.add_column("Tracking", style="magenta")
            table.add_column("Carrier", style="dim")
            
            for o in orders:
                table.add_row(
                    o.order_id,
                    o.customer_id,
                    o.status,
                    f"${o.total_amount:.2f}",
                    o.tracking_number,
                    o.carrier
                )
            console.print(table)
            
    except Exception as e:
        console.print(f"[bold red]Database Error:[/bold red] {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()
