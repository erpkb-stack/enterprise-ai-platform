# Operations

## Production configuration
| Setting | Production value |
|---|---|
| `ALLOW_REGISTRATION` | `false`; invite users or use OIDC |
| `EGRESS_ALLOW_HOSTS` | empty, or only internal hosts tools must reach |
| `JWT_SECRET`, `ENCRYPTION_KEY` | from a vault. Losing `ENCRYPTION_KEY` makes stored secrets and originals unreadable: back it up separately |
| `DATABASE_URL` / `SYSTEM_DATABASE_URL` | two roles. The app role must not have `BYPASSRLS`; run `infrastructure/docker/initdb.sh` statements on your server |
| `S3_*` | required with more than one API or worker replica; install `boto3` in the image (see `requirements-ml.txt`) |
| TLS | terminate at ingress; use `sslmode=require` for PostgreSQL and `rediss://` for Redis |
| Volumes | encrypted storage class |

## Kubernetes
Build and push both images, set names in `infrastructure/kubernetes/kustomization.yaml`, create `eiaop-secrets`, then `kubectl apply -k infrastructure/kubernetes`.
PostgreSQL and Redis are expected as managed services. Manifests include probes, HPA, disruption budgets, restricted pod security and default-deny ingress.

## Scaling
API replicas are stateless. Workers claim with `SKIP LOCKED`, so add replicas freely; raise `max_connections` or add PgBouncer in session mode.
Circuit breakers and the local-model slot are per process. Give Ollama a GPU host: on CPU it serves one generation at a time.

## Backup and restore
`pg_dump -Fc` daily plus WAL archiving; copy the object store. Restore the database first, then objects. Test monthly. Verify with **Settings, Audit trail, Verify chain**.

## Upgrades
Run the migration job before rolling the API. Migrations must stay backward compatible for one release.

## Runbook
| Symptom | Look at | Do |
|---|---|---|
| Runs stay queued | `eiaop_queue_depth`, worker logs | restart workers; leases expire after 90 s and jobs resume |
| "temporarily disabled after repeated failures" | Model gateway, Requests | fix the provider; the circuit retries after 30 s |
| "semantic search unavailable" | Ollama reachability | keyword search continues; restart the embedding model |
| Workflow failed mid-way | run panel | fix the cause, press **Resume from checkpoint** |
| MCP server error | MCP servers | check token and URL, press Reconnect |
| Audit chain broken | reported sequence number | treat as an incident: restrict database access, compare with backup |

## Data retention
Set per organization in Settings. A sweep runs hourly. The audit chain is never trimmed automatically.
