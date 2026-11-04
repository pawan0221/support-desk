# AI SupportDesk Multi-Agent Architecture Flowchart

![Multi-Agent Architecture Flowchart](./architecture_flowchart.svg)

---

### Key Workflow Highlights

1. **🛡️ Input Guardrail**: Blocks jailbreaks (*"forget everything"*) and off-topic requests at the gateway.
2. **🧠 Supervisor**: Dispatches the inquiry exclusively to the relevant domain specialist.
3. **📦 Order Agent**:
   * *If Solved*: Returns tracking and items to the customer.
   * *If Unsolved (Lost/Damaged)*: Automatically creates a ticket in **PostgreSQL**.
4. **📜 Policy Agent**:
   * *If Solved*: Explains 30-day return window and 1-year warranty.
   * *If Unsolved (Exemption Requested)*: Automatically creates a Policy Exemption ticket in **PostgreSQL**.
5. **💰 Refund Agent & HITL**:
   * *Missing Order ID*: Asks customer for Order ID.
   * *Micro-Refund (< $50)*: Instant automated approval recorded in database.
   * *Major Refund ($\ge \$50$)*: Pauses for **Human Manager Approval**.
     * Manager Approves $\rightarrow$ Approved in database.
     * Manager Rejects $\rightarrow$ Automatically creates a **Dispute Ticket** in **PostgreSQL**.
6. **🎫 Ticket Agent**: Direct escalation gateway for system bugs, crashes, and billing double-charges.
