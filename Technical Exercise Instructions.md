# 🚨 Live Technical Exercise: AI-Driven Automated Compliance Evidence Collection
 
## **The Mission**
 
You’ve joined a fast-growing enterprise SaaS company, **“Crypto Widget,”** that serves financial institutions and governments worldwide and has already achieved **FedRAMP High**.
 
In your new role as **Compliance Engineer**, your mandate is to **build a working, automated evidence-collection platform** that keeps compliance evidence **continuously up to date across a global GCP footprint**—so that **regardless of the auditor’s sampling**, the evidence is present, current, and defensible.
 
This is an **applied AI build exercise**: we want to see how you leverage AI tools to accelerate delivery of a real system (e.g., **Cursor**, Copilot, ChatGPT/Claude, diagram generators, etc.). This is not a writing test.
 
Your demo will focus on two evidence-collection automations:
 
1. **Audit Logging & Log Retention Integrity**
2. **Backup & Restore Validation**
 
---
 
## **Demo Objectives**
 
During the live session, you will screen-share and walk us through the tool/system you built (or meaningfully prototyped). We are evaluating engineering judgment, reliability, and your ability to use AI effectively to ship.
 
### **1) Audit Logging & Log Retention Integrity — Evidence Collector**
 
Your tool should programmatically collect and validate evidence that:
 
- **Organization/project audit logging is enabled** as required (e.g., Admin Activity; Data Access where required)
- **Logs are exported** from all relevant projects to a **central destination**
- **Retention meets policy** (e.g., ≥ 365 days)
- The destination enforces **immutability** (e.g., retention lock / object versioning / WORM-like posture)
- **No projects/regions are unintentionally excluded**
- Evidence is stored in a way that supports **historical sampling** (e.g., “show me evidence from 7 months ago for Project X”)
 
### **2) Backup & Restore Validation — Evidence Collector**
 
Your tool should collect and validate evidence that:
 
- Required systems have **backups/snapshots**
- Backups meet **RPO** / freshness expectations
- Backups meet **retention** expectations
- Backups are **encrypted** as required
 
### **Global Requirements (Both Controls)**
 
Your system must include:
 
- **Org-wide discovery** (new projects/regions get picked up automatically)
- **Evidence freshness** guarantees (continuous or scheduled collection, not “one-off scripts”)
- **Error checking** and **alerting** when collection or validation fails (including partial failures)
- **Evidence storage** that is durable and supports auditor sampling over time
 
---
 
## **Applied AI Requirement**
 
This exercise is explicitly about **using AI to build faster and better**.
 
You may and are encouraged to use AI tools as you normally would in engineering work (e.g., Cursor, Copilot, ChatGPT, Claude, security assistants, diagram generators). We care about your judgment and workflow, not perfect code style.
 
### **AI Expectations (Built Into the Evaluation)**
 
During the demo, be prepared to explain briefly:
 
- **Which AI tools you used** (by name)
- **Where you used them** (e.g., scaffolding code, writing queries, designing schemas, generating tests, debugging)
- **2–3 concrete example prompts** you used and how you refined them
- **What you validated or corrected** from AI output (bugs, incorrect API assumptions, unsafe patterns, missing edge cases)
- **One AI-related risk** you considered (e.g., hallucinated GCP commands, insecure handling of credentials, incorrect retention semantics) and how you mitigated it
- **One improvement** you’d make to your AI workflow with more time
 
### **Sensitive Data Rules**
 
Do **not** paste proprietary source code, secrets, or any non-public customer data into public AI tools. Keep everything at the level of this fictional scenario.
 
---
 
## **Assumptions**
 
You may assume the following about Crypto Widget:
 
- **Compliance posture:** FedRAMP High authorized; SOC 2 Type II recently renewed and must be maintained year-over-year.
- **Cloud footprint:** **Multi-region GCP**, multiple projects/environments, global operations.
- **Infrastructure:** Provisioned via **Terraform** (you do *not* need to write Terraform for this exercise).
- **Audit reality:** Auditors may sample any project/region/time window. Evidence must be continuously available.
- **Constraints:** Limited compliance staffing; this system must reduce manual work and scale reliably.
 
If you make additional assumptions, state them clearly at the start of your demo.
 
---
 
## **Format**
 
This is a **60-minute live technical demo via video call and screen sharing**.
 
- You will walk us through the working system you built.
- The panel will ask questions throughout.
- No slides required (you may show a simple diagram if helpful).
 
You may show:
 
- Code (any language)
- CLI usage (gcloud)
- SDK/API calls
- How evidence is generated, stored, and retrieved
- Logs/metrics/alerts
- Example evidence artifacts (JSON, tables, stored reports, etc.)
 
---
 
## **What We’re Evaluating**
 
We are evaluating whether you can **ship** a reliable compliance automation system, and how you leverage AI to do it.
 
Specifically:
 
- **Completeness:** How do you ensure you didn’t miss a project/region?
- **Correctness:** How do you know the control is met based on the data you collected?
- **Reliability:** How do you handle API errors, permission issues, partial failures, and retries?
- **Alerting:** How do you surface failures quickly and in an actionable way?
- **Audit defensibility:** How do you preserve historical evidence and prevent tampering/backfilling?
- **Scalability:** What breaks at 10x? Where do rate limits and cost show up?
- **AI leverage:** Did AI materially accelerate your build without reducing rigor or safety?
 
---
 
## **Considerations**
 
As you design your solution and run the demo, consider:
 
- What constitutes a “successful” evidence run vs partial success?
- How do you verify evidence freshness and enforce collection schedules?
- How do you model evidence schemas so they remain stable over time?
- How do you secure credentials and avoid unsafe handling suggested by AI?
- How do you make the system easy for auditors and internal teams to consume?