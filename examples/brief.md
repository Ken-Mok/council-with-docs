# Should our job queue automatically repeat a timed-out request?

A job creates a resource through a remote API. Sometimes the client loses its connection before the response arrives. Decide when the queue may repeat the operation. Compare waiting for an operator, immediate retry and checking the destination first.

## Decision criteria

One accepted job should create exactly one resource. Count actual resources, unresolved jobs, time to resolution and additional API calls. The product owner has not set a delay budget. Prefer a reversible first step. This is a hypothetical project with no production traces supplied. Use only these public sources. No live requests, deployment or edits.

## Common evidence

- **E1 · Idempotency.** Repeating a request with the same intent has the same effect as making it once. [AWS demonstrates EC2 RunInstances](https://aws.amazon.com/builders-library/making-retries-safe-with-idempotent-APIs/) with a client token. A late repeat can return the original instance in its terminated state. Receiving the same identity says little about whether the resource is usable now. Our API's token contract is unknown.
- **E2 · Payment processing.** An idempotency key identifies one intended operation across attempts. [Stripe describes its implementation](https://stripe.com/blog/idempotency) for POST requests. A client can repeat a charge with the same key after a lost response and avoid charging twice. An identical payload might also be a legitimate second purchase. Check whether the job carries a stable ID through restarts.
- **E3 · Incident recovery.** Time to live (TTL) is how long an item remains valid. In [GitHub's October 2018 incident](https://github.blog/news-insights/company-news/oct21-post-incident-analysis/), approximately 200,000 webhook payloads expired as the backlog drained. GitHub paused processing and increased the limit. A prolonged outage could also outlast a deduplication window. The lifetime of a webhook is a different quantity from a provider's key retention period.

## Proposed verification

A reliability engineer would join the enqueue log, attempt IDs, provider receipts and resulting resource IDs by intended operation. Include lost responses both before and after creation, a worker restart, a delay beyond the provider's retention period and two separate jobs with the same payload. Compare all three policies on the same inputs. Reject a policy that duplicates a resource or merges two legitimate jobs. Record missing destinations as unknown. No project result has been measured.
