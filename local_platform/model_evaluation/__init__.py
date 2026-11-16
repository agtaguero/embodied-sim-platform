"""In-runtime model evaluation entries: native adapters driven by a policy over RPC.

The run worker imports these in its isolated subprocess; they sit above
`benchmarks`, `integration`, `models` and the native `runners`.
"""
