"""Metadata-first generator guards. No simulator imports or runtime installers.
Wheel SHA256 is verified on original build input, never inferred from installed metadata.
"""
from __future__ import annotations
import configparser,hashlib,importlib.metadata,re,zipfile
from email.parser import BytesParser
from pathlib import Path
from packaging.utils import canonicalize_name,parse_wheel_filename
from packaging.version import Version
from .models import GeneratorBuildManifest,GeneratorInstallation,RuntimeBundleRelease,GenerationRecipe,Mode
GROUP='embodied_platform.generators'
class GeneratorPackageError(ValueError):
    def __init__(self,code,detail):self.code=code;super().__init__(detail)
def require(ok,code,detail):
    if not ok:raise GeneratorPackageError(code,detail)
def select_generator(runtime,recipe):
    require(Mode.GENERATION in runtime.supported_modes,'MODE_UNSUPPORTED','runtime does not support generation')
    found=[g for g in runtime.generator_installations if g.generator_id==recipe.generator_id]
    require(len(found)==1 and recipe.generator_id in runtime.generator_ids,'GENERATOR_UNAVAILABLE','no unique installed generator')
    g=found[0]
    require(g.generator_release_id==recipe.generator_release_id,'GENERATOR_VERSION_MISMATCH','recipe and installed release differ')
    require(recipe.method in g.methods and recipe.command_mode in g.command_modes,'GENERATOR_CAPABILITY_MISMATCH','method or command mode unsupported')
    return g
def manifest_from_runtime(runtime):
    return GeneratorBuildManifest(runtime_bundle_release_id=runtime.release_id,supported_modes=runtime.supported_modes,
        generator_ids=runtime.generator_ids,generator_installations=[g.model_copy(update={'validation_evidence_refs':[]}) for g in runtime.generator_installations],dependency_lock_ref=runtime.dependency_lock_ref)
def verify_runtime_manifest(runtime,manifest):
    require(manifest_from_runtime(runtime)==manifest,'GENERATOR_MANIFEST_MISMATCH','frozen runtime and embedded build manifest differ')
def verify_bytes(data,ref,label):
    require(len(data)==ref.size_bytes and hashlib.sha256(data).hexdigest()==ref.sha256,'GENERATOR_ARTIFACT_MISMATCH',label+' size/hash mismatch')
def parse_locked_requirements(data):
    """Strict platform-resolved locks: name==version and sha256 hashes only.
    Allows comments and backslash continuations. Resolve markers/extras upstream.
    """
    try:text=data.decode('utf-8')
    except UnicodeError as exc:raise GeneratorPackageError('GENERATOR_LOCK_INVALID','UTF-8 required') from exc
    lines=[];pending=''
    for line in text.splitlines():
        line=line.strip()
        if not line or line.startswith('#'):continue
        pending+=line[:-1].strip()+' ' if line.endswith('\\') else line
        if not line.endswith('\\'):lines.append(pending.strip());pending=''
    require(not pending,'GENERATOR_LOCK_INVALID','unfinished continuation');result={}
    for line in lines:
        parts=line.split();m=re.fullmatch(r'([A-Za-z0-9][A-Za-z0-9_.-]*)==([^\s]+)',parts[0])
        require(m is not None,'GENERATOR_LOCK_INVALID','exact requirements only')
        name=canonicalize_name(m.group(1));v=m.group(2)
        try:Version(v)
        except ValueError as exc:raise GeneratorPackageError('GENERATOR_LOCK_INVALID','exact version required') from exc
        require(name not in result,'GENERATOR_LOCK_INVALID','duplicate distribution');hashes=[]
        for part in parts[1:]:
            h=re.fullmatch(r'--hash=sha256:([a-f0-9]{64})',part)
            require(h is not None,'GENERATOR_LOCK_INVALID','only SHA256 flags accepted');hashes.append(h.group(1))
        require(bool(hashes),'GENERATOR_LOCK_INVALID','all dependencies need hashes')
        result[name]=(v,frozenset(hashes))
    return result
def verify_base_lock_subset(base_bytes,full_bytes):
    base=parse_locked_requirements(base_bytes);full=parse_locked_requirements(full_bytes)
    require(all(full.get(n)==identity for n,identity in base.items()),'GENERATOR_CORE_LOCK_CHANGED','generation layer must preserve core version and hashes')
def verify_manifest_wheels(manifest,wheel_dir,lock_bytes):
    """Trusted bounded CI inputs only; pip additionally verifies full closure and ABI."""
    if manifest.dependency_lock_ref:
        require(lock_bytes is not None,'GENERATOR_LOCK_MISSING','lock required')
        verify_bytes(lock_bytes,manifest.dependency_lock_ref,'full lock')
    locked=parse_locked_requirements(lock_bytes) if lock_bytes is not None else {};packages={};seen=set()
    for g in manifest.generator_installations:
        identity=locked.get(g.distribution)
        require(identity is not None and identity[0]==g.version and g.wheel_ref.sha256 in identity[1],'GENERATOR_LOCK_INVALID','wheel is not pinned in full lock')
        packages.setdefault(g.distribution,[]).append(g)
    for distribution,items in packages.items():
        g=items[0];path=Path(wheel_dir)/g.wheel_filename
        require(path.is_file(),'GENERATOR_ARTIFACT_MISSING',g.wheel_filename)
        verify_bytes(path.read_bytes(),g.wheel_ref,g.wheel_filename)
        try:
            name,version,_,_=parse_wheel_filename(g.wheel_filename)
            require(str(name)==distribution and version==Version(g.version),'GENERATOR_ARTIFACT_MISMATCH','wheel filename identity differs')
            with zipfile.ZipFile(path) as z:
                mf=[x for x in z.namelist() if x.endswith('.dist-info/METADATA')]
                require(len(mf)==1,'GENERATOR_ARTIFACT_MISMATCH','unique METADATA required')
                md=BytesParser().parsebytes(z.read(mf[0]))
                require(canonicalize_name(md['Name'])==distribution and Version(md['Version'])==Version(g.version),'GENERATOR_ARTIFACT_MISMATCH','METADATA differs')
                ep=mf[0].rsplit('/',1)[0]+'/entry_points.txt'
                require(ep in z.namelist(),'GENERATOR_ENTRY_POINT_MISSING','entry points missing')
                p=configparser.ConfigParser(interpolation=None,strict=True);p.optionxform=str;p.read_string(z.read(ep).decode())
                actual=dict(p.items(GROUP)) if p.has_section(GROUP) else {}
                require(actual=={x.entry_point_name:x.entry_point_value for x in items},'GENERATOR_ENTRY_POINT_MISMATCH','entry points differ')
                for name in actual:
                    require(name not in seen,'GENERATOR_ENTRY_POINT_AMBIGUOUS',name);seen.add(name)
        except GeneratorPackageError:raise
        except (ValueError,TypeError,KeyError,zipfile.BadZipFile,configparser.Error) as exc:
            raise GeneratorPackageError('GENERATOR_ARTIFACT_MISMATCH','invalid wheel metadata') from exc
def verify_installed(manifest,distributions=None):
    """No code imported. Consistency guard, not proof against a malicious image."""
    ds=list(importlib.metadata.distributions() if distributions is None else distributions)
    expected={g.entry_point_name:g for g in manifest.generator_installations};actual={};names={}
    for dist in ds:
        names.setdefault(canonicalize_name(dist.metadata['Name']),[]).append(dist)
        for ep in dist.entry_points:
            if ep.group!=GROUP:continue
            require(ep.name not in actual,'GENERATOR_ENTRY_POINT_AMBIGUOUS',ep.name);actual[ep.name]=(dist,ep)
    require(set(actual)==set(expected),'GENERATOR_INVENTORY_MISMATCH','installed inventory differs from manifest')
    approved={}
    for name,g in expected.items():
        dist,ep=actual[name]
        require(len(names.get(g.distribution,[]))==1,'GENERATOR_ENTRY_POINT_AMBIGUOUS',g.distribution)
        require(canonicalize_name(dist.metadata['Name'])==g.distribution and dist.version==g.version,'GENERATOR_VERSION_MISMATCH','installed package/version differs')
        require(ep.value==g.entry_point_value,'GENERATOR_ENTRY_POINT_MISMATCH','object reference differs');approved[g.generator_id]=ep
    return approved
def load_generator_factory(runtime,recipe,manifest,distributions=None):
    verify_runtime_manifest(runtime,manifest);g=select_generator(runtime,recipe);ep=verify_installed(manifest,distributions)[g.generator_id]
    try:factory=ep.load()
    except Exception as exc:raise GeneratorPackageError('GENERATOR_LOAD_FAILED','registered factory import failed') from exc
    require(callable(factory),'GENERATOR_LOAD_FAILED','factory is not callable');return factory
def affected_runtimes(runtimes,generator_release_id):
    return sorted(r.release_id for r in runtimes if any(g.generator_release_id==generator_release_id for g in r.generator_installations))
def validate_catalog_inventory(runtimes):
    releases={}
    for r in runtimes:
        for g in r.generator_installations:
            identity=(g.generator_id,g.distribution,g.version,g.source_commit,g.api_version,g.entry_point_group,g.entry_point_name,g.entry_point_value,tuple(sorted(g.methods)),tuple(sorted(g.command_modes)))
            require(g.generator_release_id not in releases or releases[g.generator_release_id]==identity,'GENERATOR_RELEASE_CONFLICT','one release has divergent source/API identity')
            releases[g.generator_release_id]=identity
