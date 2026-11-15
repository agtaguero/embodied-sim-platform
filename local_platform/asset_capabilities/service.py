"""Bounded, read-only projections; historical checks never grant execution readiness."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
from urllib.parse import quote

from fastapi import HTTPException

from ..native.worker_identity import worker_sources

from ..resource_files import service as file_service
from ..resources.models import Reference
from ..resources.service import reference

ROOT = Path(__file__).resolve().parents[2]
MAX_REFERENCES = 20
MAX_ADAPTATIONS = 10
MAX_FILE_OBSERVATIONS = 4096
def native_sources():
    return worker_sources('local_platform.asset_inspection.worker', ROOT)


def _stage(reason='本版本尚无此阶段检查记录'):
    return {'status': 'not_checked', 'validity': 'not_checked', 'reason': reason, 'evidence': None}


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def _limitations(data, native):
    values = list(dict.fromkeys(str(value) for value in [
        '仅汇总固定版本的声明与历史检查；不表示当前可执行或任务成功',
        *data.get('limitations', []), *(native or {}).get('limitations', [])]))
    result = [value if len(value) <= 500 else value[:480] + '…（本条已截断，请查看完整记录）' for value in values[:20]]
    if len(values) > 20:
        result[-1] = f'另有{len(values) - 19}条限制未在摘要展开，请查看完整资源及检查记录'
    return result


class AssetCapabilityService:
    def __init__(self, files, inspections):
        # Construction intentionally creates no tables, files, checks, or runtime probes.
        self.files, self.inspections = files, inspections
        self.resources, self.repo = files.resources, files.repository

    def get(self, resource_id, version_id):
        record = self.files.record(resource_id, version_id)
        return self.summaries([reference(record)])['items'][0]

    def summaries(self, refs):
        if not 1 <= len(refs) <= MAX_REFERENCES:
            raise HTTPException(422, '一次只读摘要需包含1到20个固定版本引用')
        parsed = [Reference.model_validate(ref).model_dump(mode='json') for ref in refs]
        if len({ref['version_id'] for ref in parsed}) != len(parsed):
            raise HTTPException(422, '固定版本引用不能重复')
        context = {'remaining_files': MAX_FILE_OBSERVATIONS, 'files': {}, 'summaries': {}}
        # Hash the static checker and the native worker import closure.
        # Do not import MuJoCo, launch the interpreter, or traverse runtime/model trees.
        try:
            context['checker'] = file_service.checker_identity()
        except OSError:
            context['checker'] = None
        try:
            context['native_sources'] = {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
                                         for name in native_sources()}
        except (OSError, ValueError):
            context['native_sources'] = None
        context['interpreter'] = self._interpreter()
        with self.repo.lock:
            records = []
            for ref in parsed:
                record = self.files.record(ref['resource_id'], ref['version_id'])
                if reference(record) != ref:
                    raise HTTPException(409, '能力摘要引用与固定资源版本不一致')
                records.append(record)
            items = [self._summary(record, context, include_adaptations=True) for record in records]
        return {'schema_version': 'asset-capability-summary.v1', 'items': items}

    def _interpreter(self):
        path = Path(self.inspections.python)
        try:
            info = path.stat()
            present = stat.S_ISREG(info.st_mode) and os.access(path, os.X_OK)
        except FileNotFoundError:
            return {'status': 'missing', 'reason': '已配置的资产检查解释器不存在；未检查运行库'}
        except OSError:
            return {'status': 'unknown', 'reason': '无法读取已配置解释器；未检查运行库'}
        return {'status': 'present_unverified' if present else 'missing',
                'reason': '解释器路径可执行；未启动进程或核实引擎及依赖' if present else '已配置解释器不是可执行普通文件；未检查运行库'}

    def _file_observations(self, record, context):
        version = record['version_id']
        if version in context['files']:
            return context['files'][version]
        files = record['data']['files']
        result = {'declared': len(files), 'examined': 0, 'present_unverified': 0,
                  'missing': 0, 'unsafe': 0, 'truncated': False, 'integrity': 'not_checked'}
        try:
            safe_root = stat.S_ISDIR(self.files.root.lstat().st_mode)
        except OSError:
            safe_root = False
        for file in files:
            if not context['remaining_files']:
                result['truncated'] = True
                break
            context['remaining_files'] -= 1
            result['examined'] += 1
            if not safe_root:
                result['unsafe'] += 1
                continue
            try:
                info = (self.files.root / file['sha256']).lstat()
                key = 'present_unverified' if stat.S_ISREG(info.st_mode) and info.st_size == file['size_bytes'] else 'unsafe'
            except FileNotFoundError:
                key = 'missing'
            except OSError:
                key = 'unsafe'
            result[key] += 1
        context['files'][version] = result
        return result

    def _latest(self, table, version_id):
        # Table identifiers are internal constants; clients supply only bound version IDs.
        condition = " AND coalesce(json_extract(document,'$.inspection_type'),'asset')='asset'" if table == 'asset_inspections' else ''
        row = self.repo.db.execute(f'SELECT document FROM {table} WHERE version_id=?{condition} '
                                   'ORDER BY created_at DESC,id DESC LIMIT 1', (version_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def _evidence(self, record, report, native):
        prefix = 'asset-inspections' if native else 'resource-files'
        url = f"/api/{prefix}/{record['resource_id']}/versions/{record['version_id']}"
        if not native:
            url += '/checks'
        return {'id': report.get('id'), 'created_at': report.get('created_at'),
                'status': report.get('status', 'unknown'), 'url': url}

    def _stage_from(self, record, report, status, context, *, native=False):
        if report is None:
            return _stage()
        result = {'status': status if status in {'passed', 'failed', 'unsupported', 'not_checked'} else 'unknown',
                  'validity': 'historical', 'reason': '本版本历史检查；当前文件字节及运行环境未复核，执行前须重新核对',
                  'evidence': self._evidence(record, report, native)}
        reasons = []
        if report.get('resource') != reference(record):
            reasons.append('检查的资源身份与此固定版本不一致')
        if native:
            identity = report.get('runtime_identity')
            if isinstance(identity, dict) and identity.get('schema_version') == 'asset-native-runtime.v1':
                body = {key: value for key, value in identity.items() if key != 'sha256'}
                if hashlib.sha256(_encoded(body)).hexdigest() != identity.get('sha256'):
                    reasons.append('历史原生运行身份摘要不一致')
                if context['native_sources'] is not None and identity.get('sources') != context['native_sources']:
                    reasons.append('资产原生检查源码已变化')
            else:
                result['reason'] = '历史检查缺少可核对的原生身份；当前有效性未知，需重新检查'
            if context['native_sources'] is None:
                result['reason'] = '无法核对当前原生检查源码；仅保留历史结果，当前有效性未知'
            if report.get('status') != 'completed':
                result.update(status='unknown', validity='unknown', reason='最近一次原生检查未完整结束；不能视为阶段通过')
        elif not report.get('checker_sha256'):
            result['reason'] = '历史静态检查缺少检查器身份；当前有效性未知，需重新检查'
        elif context['checker'] is not None and (report['checker_sha256'] != context['checker']
                                               or context['checker'] != file_service.LOADED_CHECKER_SHA256):
            reasons.append('文件检查器或已加载检查器身份已变化')
        elif context['checker'] is None:
            result['reason'] = '无法核对当前文件检查器源码；仅保留历史结果，当前有效性未知'
        observed = self._file_observations(record, context)
        if observed['missing'] or observed['unsafe']:
            reasons.append('当前声明文件缺失、长度不符或无法安全读取')
        if reasons:
            result.update(validity='stale', reason='；'.join(reasons) + '；历史结果保留，需重新检查')
        return result

    def _preview(self, record):
        version = record['version_id']
        rows = self.repo.db.execute('''SELECT a.document,g.sha256,length(g.body) FROM asset_inspections a
            JOIN asset_inspection_geometry g ON g.report_id=a.id WHERE a.version_id=?
            AND coalesce(json_extract(a.document,'$.inspection_type'),'asset')='asset'
            ORDER BY a.created_at DESC,a.id DESC LIMIT 10''', (version,))
        for row in rows:
            report = json.loads(row[0]); geometry = report.get('geometry', {})
            if (report.get('resource') == reference(record) and geometry.get('sha256') == row[1]
                    and geometry.get('byte_count') == row[2] and report.get('status') == 'completed'
                    and report.get('engine_load', {}).get('status') == 'passed'):
                return {'kind': 'native', 'url': '/api/asset-inspections/reports/' + quote(report['id'], safe='') + '/geometry',
                        'sha256': row[1], 'report_id': report['id'], 'historical': True}, '保存的本版本检查几何；读取时再核对摘要，不代表当前执行资格'
        data = record['data']
        # This chooses only the existing visual endpoint, never engine or physics capability.
        visual = (record['kind'] == 'asset' and data['format'] == 'glb') or (
            record['kind'] == 'adaptation' and str(data.get('entrypoint', '')).lower().endswith('.glb'))
        if visual and data['files'] and data.get('entrypoint'):
            return {'kind': 'glb', 'url': f"/api/asset-inspections/{record['resource_id']}/versions/{version}/visual-bundle",
                    'resource_sha256': record['content_sha256']}, '仅提供视觉入口；打开时核对实际文件和视觉限制，不授予物理能力'
        return None, '本版本没有可读回的原生几何或已声明文件的GLB视觉入口'

    def _summary(self, record, context, *, include_adaptations=False):
        version = record['version_id']
        if version not in context['summaries']:
            native = self._latest('asset_inspections', version)
            static = self._latest('resource_file_checks', version)
            data = record['data']
            source = None
            if record['kind'] == 'adaptation':
                source = self.resources._get(data['asset']['resource_id'], data['asset']['version_id'])
                if reference(source) != data['asset']:
                    raise HTTPException(409, '适配版本的源资产身份不一致')
            observed_model = native.get('model', {}) if native and native.get('resource') == reference(record) else {}
            preview, preview_reason = self._preview(record)
            result = {'resource': reference(record), 'name': record['name'], 'source': record['source'],
                      'asset_type': (source or record)['data']['asset_type'],
                      'format': data.get('format'), 'source_asset': reference(source) if source else None,
                      'engine': data.get('engine') if source else observed_model.get('engine'),
                      'engine_version': data.get('engine_version') if source else observed_model.get('engine_version'),
                      'method': data.get('method') if source else None,
                      'stages': {'static': self._stage_from(record, static, static.get('status') if static else None, context),
                                 'engine_load': self._stage_from(record, native, native.get('engine_load', {}).get('status') if native else None, context, native=True),
                                 'short_step': self._stage_from(record, native, native.get('physics', {}).get('status') if native else None, context, native=True),
                                 'task': _stage('资产检查不授予任务资格；须在具体机器人、控制器和任务组合中单独验证')},
                      'dependencies': {'files': self._file_observations(record, context),
                                       'interpreter': dict(context['interpreter']),
                                       'runtime': {'status': 'unknown', 'reason': '本次读取未启动引擎，未核实运行库、插件或其他运行依赖'}},
                      'limitations': _limitations(data, native),
                      'preview': preview, 'preview_reason': preview_reason,
                      'adaptations': {'items': [], 'total': 0, 'truncated': False}}
            context['summaries'][version] = result
        result = context['summaries'][version]
        if not include_adaptations or record['kind'] != 'asset':
            return result
        base = ''' FROM resource_references ref JOIN versions v ON v.id=ref.source_id
            JOIN resources r ON r.id=v.resource_id WHERE ref.target_id=? AND ref.path='data.asset' AND r.kind='adaptation' '''
        count = self.repo.db.execute('SELECT count(*)' + base, (version,)).fetchone()[0]
        rows = self.repo.db.execute('SELECT v.resource_id,v.id' + base +
            "ORDER BY json_extract(v.document,'$.created_at') DESC,v.id LIMIT ?", (version, MAX_ADAPTATIONS)).fetchall()
        items = []
        for resource_id, version_id in rows:
            adapted = self.resources._get(resource_id, version_id)
            if adapted['data']['asset'] != reference(record):
                raise HTTPException(409, '适配来源必须精确匹配此资产版本')
            items.append(self._summary(adapted, context))
        return {**result, 'adaptations': {'items': items, 'total': count, 'truncated': count > len(items)}}
