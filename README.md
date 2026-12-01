# Azure SRE Agent Demo – Contoso Orders

A small Python (FastAPI) API on Azure App Service with built-in failure scenarios. You can switch each one on and off, then let [Azure SRE Agent](https://learn.microsoft.com/azure/sre-agent/overview) investigate it.

## Architecture

```mermaid
flowchart LR
    U[Users / load.sh] --> W[App Service<br/>Contoso Orders API]
    W -- Managed Identity --> S[(Storage Blob<br/>product catalog)]
    W -- OpenTelemetry --> AI[Application Insights]
    W -- Diagnostic settings --> LA[Log Analytics]
    AI --> LA
    AT[Availability test] --> W
    M[Azure Monitor metric alerts] --> SRE[Azure SRE Agent]
    SRE -. reads .-> AI & LA & W & S
    SRE -. deployment correlation .-> GH[GitHub repo]
```

| Resource | Purpose |
| --- | --- |
| App Service (Linux B1, Python 3.12) | Hosts the API, with a system-assigned managed identity and a `/health` health check |
| Storage account (blob `catalog`) | Dependency used by `/api/products` (Entra ID auth only) |
| Application Insights + Log Analytics | Requests, dependencies, exceptions, logs, and App Service platform/console/HTTP logs |
| Availability test | Calls `/health` from 3 regions every 5 minutes |
| Metric alerts | `http-5xx`, `slow-response`, `high-memory`, `health-check`, `high-cpu`, `availability`. SRE Agent picks these up as incidents. |

## API

| Endpoint | Description |
| --- | --- |
| `GET /health` | Health probe |
| `GET /api/products` | Reads the catalog from Blob Storage |
| `GET /api/products/{id}` | Gets a single product |
| `POST /api/orders` | `{"product_id":"sku-001","quantity":1}` |
| `GET /api/faults` | Shows which faults are active |

## What you need

1. **An Azure subscription**, plus **Owner** or **User Access Administrator** on it. You need these roles to grant RBAC to the app's managed identity and to the SRE Agent.
2. **A region where SRE Agent is available.** Check the SRE Agent docs for supported regions. The demo app itself can run in any region.
3. **Tools:** [Azure Developer CLI (`azd`)](https://aka.ms/azd-install), Azure CLI (`az`), and `bash`/`curl`.
4. **A GitHub repository** containing this code. Optional, but recommended for the deployment-correlation and code-root-cause scenarios.
5. **Optional integrations:** Microsoft Teams or Outlook for notifications, and PagerDuty or ServiceNow if you want to show external incident platforms.

## 1. Deploy the app

```bash
cd azure-sre-app
azd auth login
az login
azd up            # choose an environment name, subscription and region
```

Confirm it works:

```bash
source <(azd env get-values)
curl $WEB_APP_URL/health
curl $WEB_APP_URL/api/products
```

Generate baseline traffic for about 10 minutes. This gives SRE Agent a "normal" baseline to compare against:

```bash
chmod +x scripts/*.sh
DURATION=600 ./scripts/load.sh
```

## 2. Create and configure the SRE Agent

1. Go to the [Azure SRE Agent portal](https://sre.azure.com/) and create a new agent.
2. Add the resource group `rg-<env-name>` to the agent's **managed resources**.
3. Choose the permission level. Start with **Reader** and **Review** run mode, so the agent proposes mitigations and you approve them.
4. **Incident platform:** go to **Incidents** > **Connect an incident platform** > **Azure Monitor**. The agent's managed identity needs **Monitoring Contributor** on the subscription to pick up alerts.
5. **Custom agent (optional, holds your instructions):** go to **Build + setup** > **Workflows** > **Agent Canvas** and create a custom agent, for example `contoso-orders-investigator`, with these instructions:
   > Investigate the alert using Application Insights, Log Analytics, App Service diagnostics and the Activity Log. Identify what changed, the probable root cause, and propose a mitigation. Do not restart or change configuration without approval.
6. **Response plan:** go to **Incidents** > **Triggers & response plans** > **Create a response plan**. Set:
   - **Severity:** Sev1 and Sev2. The demo alerts use these severities.
   - **Response subagent:** the custom agent from step 5, or the default agent.
   - **Agent autonomy level:** **Review**.

   If you turned on a **quickstart** response plan during setup, delete it so incidents aren't handled twice.
7. **Source code:** connect the GitHub repo so the agent can link incidents to commits.
8. **Notifications (optional):** connect Teams or Outlook.

## 3. Run the scenarios

Before each scenario, run `./scripts/scenario.sh reset`. Then switch the scenario on, run `./scripts/load.sh` in a second terminal, and wait 5–10 minutes for the alert to fire.

| # | Scenario | Trigger | Symptom / alert | What the agent should find | Expected mitigation |
| --- | --- | --- | --- | --- | --- |
| 1 | **High latency** | `./scripts/scenario.sh latency on` | `slow-response` | App setting `FAULT_LATENCY_MS` changed (Activity Log); request duration jumped right after it | Revert the app setting |
| 2 | **Error spike** | `./scripts/scenario.sh errors on` | `http-5xx` | `ConnectionError: inventory-service returned 503` exceptions in App Insights; appeared after a config change | Revert the setting or investigate the downstream service |
| 3 | **Memory leak** | `./scripts/scenario.sh memory-leak on` | `high-memory` (after about 15–25 min) | Memory working set grows steadily while traffic stays flat | Restart the app as a short-term fix, scale up, or fix the code (`_order_cache`) |
| 4 | **CPU saturation** | `./scripts/scenario.sh cpu on` | `high-cpu`, rising latency | Plan CPU near 100% with no matching traffic increase | Scale up or out, or revert the change |
| 5 | **Failing health check** | `./scripts/scenario.sh health on` | `health-check`, `availability` | `/health` returns 503 and the availability test fails from every location | Revert `FAULT_HEALTH_FAIL` |
| 6 | **Bad configuration / crash loop** | `./scripts/scenario.sh bad-config on` | `availability`, `http-5xx` | Container fails to start with `KeyError: 'CATALOG_CONTAINER'` (console logs); app setting deleted (Activity Log) | Restore the app setting |
| 7 | **Dependency / network failure** | `./scripts/scenario.sh storage-network on` | `http-5xx` on `/api/products` | Blob dependency calls fail with 403 `AuthorizationFailure`; storage `publicNetworkAccess` changed to `Disabled` | Re-enable public network access, or add a private endpoint |
| 8 | **App stopped** | `./scripts/scenario.sh app-down on` | `availability` | Activity Log shows a "Stop Web App" operation and who ran it | Start the app |
| 9 | **Code bug** (no config change) | `BAD_ORDERS=1 ./scripts/load.sh` | `http-5xx` on `POST /api/orders` | `KeyError: 'sku-999'` in `create_order` in [src/main.py](src/main.py). With GitHub connected, the agent can point to the exact line and suggest a fix (return 404 for unknown products) | Code fix / pull request or GitHub issue |
| 10 | **Bad deployment** | Commit a regression (for example, raise an exception in `list_products`), push it, then run `azd deploy` | `http-5xx` / `availability` | Agent correlates the incident with the latest deployment and commit | Roll back the deployment |

Some faults use app settings. Changing an app setting restarts the app and creates an **Activity Log** entry, which gives the agent a realistic "what changed?" signal to find.

## 4. Other SRE Agent capabilities to try

**Ad-hoc chat (investigate and advise)**
- "What changed in `rg-<env>` in the last hour?"
- "Why is my web app returning 500 errors?"
- "Show me the slowest requests in Application Insights for the last 30 minutes."
- "Write a KQL query that charts exceptions by type for my app."
- "Is my app following App Service best practices?" Try asking about health check, Always On, and scale-out.
- "Visualize the resources in my resource group and how they connect."

**Scheduled tasks** (Automation → Scheduled task)
- Daily health report: error rate, p95 latency, and availability for the last 24 hours, posted to Teams.
- Weekly security and compliance sweep: TLS version, HTTPS only, public network access, managed identity usage.
- Cost check: report the SKUs in the resource group and possible rightsizing.

**Run modes**
- Run a scenario in **Review** mode and approve the mitigation yourself.
- Switch to **Autonomous** mode and rerun scenario 8 (app stopped). The agent should start the app on its own.

**Extensibility**
- **Skill or runbook:** add an Azure CLI skill that runs `az webapp config appsettings set ... FAULT_*=off` as the approved "revert fault" runbook.
- **Custom agent:** an "App Service specialist" with instructions specific to this app, for example "the catalog lives in blob container `catalog`".
- **Python tool:** call `GET /api/faults` to report the active faults.
- **Hooks / tool policies:** set `az webapp restart` to *ask*, and storage updates to *deny*, so you can see the governance controls work.
- **Memory:** run the same scenario twice. On the second run, the agent should reuse the earlier root cause.

## Run locally

```bash
cd src
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
CATALOG_CONTAINER=catalog FAULT_LATENCY_MS=500 uvicorn main:app --reload
```

Without `STORAGE_ACCOUNT_URL` or `APPLICATIONINSIGHTS_CONNECTION_STRING` set, the app uses a built-in catalog and doesn't send telemetry.

## Cost and cleanup

The main costs are App Service B1, Log Analytics ingestion, and the availability test. SRE Agent is billed separately; check its pricing page. Delete everything when you finish:

```bash
./scripts/scenario.sh reset
azd down --purge
```