# Operations

## Azure resources

| Resource | Purpose |
|---|---|
| Container Apps environment (North Central US) | Runs the API and two jobs: `ingest` (pinned corpus) and `evals` (test set). |
| Container Registry (East US 2) | Images, built with `az acr build`; the registry stayed where it was first created. |
| PostgreSQL Flexible Server, B1ms, with `pgvector` | Chunks, embeddings, filings, metrics and red flags. |
| Storage account, Blob | Raw filings. |
| Key Vault | The database URL. |
| User-assigned managed identity | Registry pull, Blob, Key Vault and Azure OpenAI. No keys in the app. |
| Azure OpenAI, `gpt-4.1-mini`, Standard deployment | Answers; key-based access disabled. |
| Log Analytics workspace | Container logs; named per region. |
| Budget | $200 with alerts at 30, 60 and 80%. |

All of it is in [`infra/`](../infra/). Secrets and state (`prod.tfvars`, `terraform.tfstate`) are gitignored.

## Deploy

```bash
az login
cp infra/prod.tfvars.example infra/prod.tfvars   # fill in subscription, budget e-mail
scripts/azure_deploy.sh
```

The script runs four idempotent stages, because some values only exist after earlier resources do:

1. Resource group, registry and budget; then build the image in the registry (skipped if the tag exists).
2. The Container Apps environment and the API, so a bad image fails fast.
3. Everything else: Postgres and its firewall rule, Key Vault, the jobs.
4. Run the `ingest` job (about 5 minutes; filings already loaded are skipped), restart the API so it rebuilds its keyword index, and wait for `/health`.

To ship a code change:

```bash
TAG=$(git rev-parse --short=12 HEAD)
az acr build -r <registry> -t hyper-diligence:$TAG .
terraform -chdir=infra apply -var-file=prod.tfvars -var=image_tag=$TAG
```

## Day to day

| Task | Command |
|---|---|
| Health | `curl <app-url>/health` returns `{"status":"ok","chunks":1470}` |
| Logs | `az containerapp logs show -n ca-hyperdiligence-api -g <rg> --follow` |
| Re-run evals in Azure | `az containerapp job start -n <evals-job> -g <rg>` |
| Re-ingest | `az containerapp job start -n <ingest-job> -g <rg>` |
| Tear down | `scripts/azure_teardown.sh` |

## From AWS to Azure

The first version ran on AWS: one EC2 `t3.micro` with Docker Compose, Postgres in a container on the same machine, raw filings in S3, and a GitHub Actions job that deployed over SSH. The workflow remains in `.github/workflows/deploy.yml` as a manual option, documented in [`deploy/EC2.md`](../deploy/EC2.md).

| | AWS | Azure |
|---|---|---|
| Compute | EC2 + Docker Compose | Container Apps: API and jobs |
| Database | Postgres container | PostgreSQL Flexible Server |
| Raw filings | S3 | Blob Storage |
| Access | IAM role; SSH key in CI secrets | One managed identity; Key Vault |
| Answers | Quoted passages | Azure OpenAI, key access off |
| Deploy | SSH from Actions | Terraform, four stages |

The application reads its storage backend, database URL and model provider from the environment, so the move was configuration, not a rewrite.

What broke on the way, and the fix:

| Problem | Fix |
|---|---|
| The Python base image moved to Debian trixie, which has no Java 17 package, so Spark failed. | Pinned the base image to bookworm. |
| PostgreSQL Flexible Server is not offered to this subscription in East US 2. | Moved the workload to North Central US, which has Flexible Server and `gpt-4.1-mini` quota; the registry stayed in East US 2. |
| Azure keeps the names of deleted Log Analytics workspaces reserved. | The workspace name includes the region. |
| The consumption plan sends traffic from 184 outbound IPs; one firewall rule each took minutes to create. | One "allow Azure services" rule, with TLS and a Key Vault password. The production step is a VNet with a private endpoint. |

## Not done

Private networking, user sign-in, CI/CD to Azure (deploys run from the script) and Azure AI Content Safety. Each is listed because a production deployment would need it.
