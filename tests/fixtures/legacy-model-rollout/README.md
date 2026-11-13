# Legacy synthetic rollout reader fixtures

Generated from the controlled Runtime/Client doubles at commit ea80c54 before retiring
the model collector. These tiny compressed fixtures contain no real model, GPU,
benchmark or user data. They preserve model-rollout.v1 bytes for reader, alignment,
preview and tamper regression tests. The old implementation hash is provenance,
not a current admission claim. Two asymmetric image pixels verify orientation.

```json
[
  {
    "file": "task-failure.zip",
    "bytes": 8931,
    "sha256": "5ab9224a4569144d863c94a6d12c595818eca7511b7c87020473f9819c51bde1",
    "outcome": "TASK_FAILURE"
  },
  {
    "file": "success.zip",
    "bytes": 7500,
    "sha256": "df7011c41073646cb33de109279d016d822b1b6cbaf0191a05fd6d1245691232",
    "outcome": "SUCCESS"
  }
]
```
