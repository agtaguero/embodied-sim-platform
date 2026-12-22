"""Recreate the reviewed RoboTwin compile inputs from a sealed native build, using only the standard library."""

from hashlib import sha256
import json
import re

if __package__:
    from . import check_robotwin_inputs as inputs, robotwin_toolchain as tools
else:
    import check_robotwin_inputs as inputs
    import robotwin_toolchain as tools


FAMILY = "config/runtime-specs/robotwin/"
INPUTS = FAMILY + "image-inputs/"
GCC = "gcc-11.4.0-x86_64-linux-gnu.tar"


def _bytes(value):
    """The same canonical bytes as robotwin_candidate.compile_contract."""
    return (json.dumps(value, sort_keys=True) + "\n").encode()


def _worker(read, spec, inventory, pins):
    raw = read(INPUTS + "evaluation.json")
    proposal = json.loads(raw)
    staged, = inventory["runtimes"]
    runtime = proposal["runtime"]
    wheels = staged["staged_wheels"]
    product = proposal["toppra"]
    if (pins["schema"] != "sim-platform-robotwin-products.v1" or pins["role"] != inputs.ROLE
            or sha256(raw).hexdigest() != pins["proposal_sha256"]
            or any(spec[k] != proposal[k] for k in ("base_image", "runtime_python_image", "system_packages"))
            or spec["runtimes"] != [runtime] or staged["lock_sha256"] != runtime["lock_sha256"]
            or wheels.get(product["filename"]) != product["sha256"]
            or sha256(_bytes(wheels)).hexdigest() != pins["staged_wheels_sha256"]
            or sha256(read(INPUTS + "evaluation-sources.lock.json")).hexdigest() != pins["source_lock_sha256"]
            or sha256(read(INPUTS + "evaluation-linux-amd64-cp311.wheels.lock.txt")).hexdigest() != pins["wheel_lock_sha256"]):
        raise ValueError("RoboTwin worker differs from the reviewed source products or wheel set")
    return proposal


def _sources(read, root, spec, records, pins):
    # The candidate used the catalog from the then-current tree. Ordinary builds
    # must verify the archived protocol, even when HEAD has moved on.
    if (spec["sources"] != json.loads(read(INPUTS + "sources.lock.json"))["sources"]
            or sha256(_bytes(records)).hexdigest() != pins["sources_sha256"]):
        raise ValueError("RoboTwin source selection differs from the reviewed checkouts")
    protocol = pins["protocol"]
    name = protocol["id"]
    if not re.fullmatch(r"robotwin-[a-z0-9-]+\.v[0-9]+", name):
        raise ValueError("Unexpected RoboTwin protocol")
    index = json.loads(read("config/evaluation-protocols/index.json"))["protocols"]
    entry, = [item for item in index if item["id"] == name]
    raw = read("config/evaluation-protocols/" + name + ".json")
    doc = json.loads(raw)
    canonical = json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
    source, = doc["sources"]
    main = records[0]
    if (entry.get("retired") or entry["file"] != name + ".json" or sha256(raw).hexdigest() != entry["sha256"]
            or sha256(canonical).hexdigest() != protocol["sha256"] or doc["id"] != name
            or source["id"] != "robotwin" or source["revision"] != main["commit"]
            or source["repository"].removesuffix(".git") != main["repository"].removesuffix(".git")
            or len(source["files"]) != protocol["matched"]):
        raise ValueError("RoboTwin requires the active reviewed evaluation protocol")
    checkout = root / main["destination"]
    for item in source["files"]:
        path = checkout / inputs.build.source_path(item["path"])
        if (path != path.resolve() or not path.is_file() or path.stat().st_size > 2_000_000
                or sha256(path.read_bytes()).hexdigest() != item["sha256"]):
            raise ValueError("RoboTwin protocol file differs: " + item["path"])
    if (not (checkout / "XPolicyLab/client_server/ws/__init__.py").is_file()
            or not (root / "robotwin-curobo-source/src/curobo/content/configs/robot/ur10e.xrdf").is_file()
            or not (checkout / "scripts/__init__.py").is_file()):
        raise ValueError("Incomplete RoboTwin client, scripts or cuRobo configuration")
    for path, key in (("data/decode_image_bit.py", "codec_sha256"), ("scripts/collect_data.py", "collector_sha256")):
        selected = checkout / path
        if (selected != selected.resolve() or not selected.is_file()
                or sha256(selected.read_bytes()).hexdigest() != pins[key]):
            raise ValueError("RoboTwin worker file differs: " + path)


def _toolchain(read, build_inputs, store, output, reserve):
    compiler = tools.libero_toolchain.locked(lambda path: read(path.relative_to(inputs.build.ROOT).as_posix()))
    cuda = inputs.cuda_inputs(read("scripts/setup/cuda_build.py"))
    expected = {GCC: compiler["archive"]["sha256"], **cuda}
    if (len(build_inputs) != len(expected)
            or {row["filename"]: row["sha256"] for row in build_inputs} != expected):
        raise ValueError("Select the reviewed GCC and three CUDA archives from the catalog")
    # Verify the same buffers passed to the extractors, including archive member restrictions.
    return tools.stage(read, store.blob(expected[GCC]), None, output, reserve, store=store)


def compile_receipt(read, spec, inventory):
    """Record the reviewed compilation inputs. Only an image build can prove compilation."""
    pins = json.loads(read(INPUTS + "evaluation-products.lock.json"))
    _worker(read, spec, inventory, pins)
    if (sha256(_bytes(inventory["sources"])).hexdigest() != pins["sources_sha256"]
            or not re.fullmatch("[a-f0-9]{64}", pins["compiler_inputs_sha256"])):
        raise ValueError("Unexpected RoboTwin source records or compiler inputs")
    inputs.architecture_list(pins["torch_cuda_arch_list"])
    return {key: pins[key] for key in ("compiler_inputs_sha256", "torch_cuda_arch_list")}


def stage(context, spec, inventory, store, reserve=0):
    """Called after standard wheel, archive and sparse Git staging. No compiler or package is run here."""
    def read(name):
        return (context / name).read_bytes()

    materials = context / "native-materials"
    pins = json.loads(read(INPUTS + "evaluation-products.lock.json"))
    proposal = _worker(read, spec, inventory, pins)
    product = proposal["toppra"]
    if (materials / "wheels" / product["filename"]).stat().st_size != product["bytes"]:
        raise ValueError("Unexpected toppra product size")
    _sources(read, materials / "sources", spec, inventory["sources"], pins)
    repo = materials / "sources/robotwin-curobo-source"
    source = json.loads(read(FAMILY + "source.json"))["curobo"]
    tag = context / INPUTS / ("curobo-" + source["tag"] + ".ref")
    proof = inputs.replay_tag(repo, source, tag, proposal["curobo_tag_sha256"])
    extensions = inputs.extensions(repo)
    # Both the clean tagged checkout and the exact reviewed wheel set are bound
    # above. Reuse that dependency resolution, then pip check the actual image.
    curobo = {**source, **proof, **pins["curobo_requirements"], **extensions}
    wheels = inventory["runtimes"][0]["staged_wheels"]
    torch, = [name for name in wheels if name.startswith("torch-")]
    lines = inputs.build.locked_wheel_requirements((materials / "locks/robotwin.txt").read_bytes())
    versions = dict(line.split()[0].split("==") for line in lines)
    target = inputs.staged_torch_target(materials / "wheels" / torch, versions, pins["torch_cuda_arch_list"])
    toolchain = _toolchain(read, spec["build_inputs"], store, materials / "robotwin-tools", reserve)
    raw = _bytes(dict(curobo=curobo, target=target, tools=toolchain))
    if sha256(raw).hexdigest() != pins["compiler_inputs_sha256"]:
        raise ValueError("RoboTwin compilation differs from the reviewed target, sources or toolchain")
    with (materials / "robotwin-build.json").open("xb") as stream:
        stream.write(raw)
    inventory["robotwin"] = compile_receipt(read, spec, inventory)
