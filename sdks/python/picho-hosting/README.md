# Picho Hosting Python SDK

This SDK submits and inspects deployment intents through the Picho control plane. It does not execute deployments locally.

```python
from picho_hosting import PichoClient

client = PichoClient(
    base_url="http://127.0.0.1:8080",
    access_token="YOUR_OPERATOR_BEARER_TOKEN",
)

deployment = client.create_deployment(
    name="demo-site",
    repository_url="https://github.com/example/demo-site",
    runtime="python",
    branch="main",
    idempotency_key="demo-site-release-2026-12-22-001",
)
print(deployment["deployment_id"], deployment["status"])

current = client.get_deployment(deployment["deployment_id"])
print(current["status"])
```

The `Idempotency-Key` must be unique per intended request. Repeating the same key and payload returns the original deployment. Reusing it with a different payload returns HTTP 409.

The API currently accepts only declarative repository/runtime metadata. It does not accept shell commands, Docker arguments, secrets, or arbitrary environment values. Provisioning is disabled until the isolated worker milestone is implemented.
