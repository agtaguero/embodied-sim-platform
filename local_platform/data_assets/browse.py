"""Paginated display index. Only frozen metadata and recorded check summaries."""
from copy import deepcopy
import json

from fastapi import HTTPException

from local_platform.data_assets.manifest import read_manifest
from local_platform.data_assets.relations import DataAssetRelations
from ..read_cache import ReadCache, file_stamp


class AssetBrowser:
    def __init__(self, assets):
        self.assets = assets
        self.manifests = ReadCache(max_entries=1024, max_bytes=32 * 1024**2,
                                   weight=lambda value: len(str(value)))

    @staticmethod
    def summary(version):
        value = deepcopy(version)
        descriptor = value['descriptor']
        descriptor['files'] = []
        descriptor['process'] = {key: descriptor['process'].get(key) for key in ('kind', 'method_id')}
        descriptor['lineage'] = {'episode_count': len(descriptor['lineage'].get('episode_sha256', [])) or None}
        for key in ('last_integrity_check', 'last_rollout_check'):
            value.pop(key, None)
        if 'rollout_binding' in value:
            value['rollout_binding']['report'] = {'outcome': value['rollout_binding']['report']['outcome']}
        return value

    def read(self, *, mode='datasets', query='', benchmark_id='', kind='', dataset_id='', page=1, page_size=20, usable=False):
        if mode not in {'sources', 'datasets'} or type(page) is not int or page < 1 or not 1 <= page_size <= 100:
            raise HTTPException(422, '无效浏览条件')
        if kind not in ({'', 'managed', 'rollout'} if mode == 'datasets' else {'', 'OFFICIAL_RELEASE', 'CUSTOM_SOURCE'}):
            raise HTTPException(422, '无效数据类型')
        with self.assets._read() as db:
            # Read scalar index columns; hydrate descriptors for the requested
            # page only. Older bound versions stay visible after a derivation.
            source = ''' FROM versions v JOIN assets a ON a.id=v.asset_id
                LEFT JOIN managed_bindings m ON m.version_id=v.id
                LEFT JOIN rollout_bindings r ON r.version_id=v.id'''
            clauses = ["(m.version_id IS NOT NULL OR r.version_id IS NOT NULL)"] if mode == 'datasets' else [
                "v.version=(SELECT MAX(v2.version) FROM versions v2 WHERE v2.asset_id=a.id AND v2.publication_kind!='PLATFORM_DERIVED')"]
            values = []
            if usable:
                clauses.append('v.archived=0 AND m.version_id IS NOT NULL')
            if kind:
                clauses.append(('m.version_id IS NOT NULL' if kind == 'managed' else 'r.version_id IS NOT NULL')
                               if mode == 'datasets' else 'v.publication_kind=?')
                if mode == 'sources': values.append(kind)
            if dataset_id:
                clauses.append('m.dataset_id=?'); values.append(dataset_id)
            if query.strip():
                clauses.append("instr(lower(a.name || ' ' || a.id || ' ' || v.id || ' ' || v.descriptor),lower(?))>0")
                values.append(query.strip())
            where = ' WHERE ' + ' AND '.join(clauses)
            linked = {row[0] for row in db.execute('SELECT dataset_id FROM managed_bindings')}
        unbound, invalid_ids = [], []
        generation = self.assets.dataset_assets.generation if self.assets.dataset_assets else None
        if mode == 'datasets' and kind != 'rollout' and generation and not usable:
            for path in generation.datasets.glob('*/manifest.json'):
                if path.parent.name.startswith('.') or path.parent.name in linked or (dataset_id and path.parent.name != dataset_id):
                    continue
                try:
                    manifest = self.manifests.get((str(path), file_stamp(path)), lambda: read_manifest(path.parent))
                except (OSError, ValueError):
                    invalid_ids.append(path.parent.name)
                    continue
                if query.strip() and query.strip().lower() not in str(manifest).lower():
                    continue
                unbound.append({k: v for k, v in manifest.items() if k not in {'episodes', 'export_summary'}})
        # SQLite counts, filters and pages the combined scalar index. Neither
        # descriptors nor multi-version details are materialized off-page.
        cte = """WITH candidates AS (SELECT v.id,v.asset_id,v.created_at,v.benchmark_id,
            a.name,a.description,a.created_at AS asset_created_at,NULL AS dataset""" + source + where + """
            UNION ALL SELECT json_extract(value,'$.id'),NULL,json_extract(value,'$.created_at'),
            json_extract(value,'$.benchmark_id'),NULL,NULL,NULL,value FROM json_each(?)) """
        args = (*values, json.dumps(unbound))
        selected_where = ' WHERE benchmark_id=?' if benchmark_id else ''
        selected_args = (*args, benchmark_id) if benchmark_id else args
        with self.assets._read() as db:
            benchmarks = [row[0] for row in db.execute(cte +
                "SELECT DISTINCT benchmark_id FROM candidates WHERE benchmark_id IS NOT NULL ORDER BY benchmark_id", args)]
            total = db.execute(cte + 'SELECT COUNT(*) FROM candidates' + selected_where, selected_args).fetchone()[0]
            offset = (page - 1) * page_size
            selected = []
            if offset < total:
                selected = [dict(row) for row in db.execute(cte + 'SELECT * FROM candidates' + selected_where +
                    ' ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?', (*selected_args, page_size, offset))]
        items, datasets = [], []
        with self.assets._read() as db:
            relations = DataAssetRelations(self.assets, db)
            for row in selected:
                if row['dataset'] is not None:
                    dataset = json.loads(row['dataset'])
                    method = relations.provenance.trajectory_method(dataset)
                    if method:
                        dataset['trajectory_method'] = method
                    datasets.append(dataset)
                    continue
                version = self.summary(self.assets._present_version(db, self.assets._version(db, row['id']), relations, parents=False))
                items.append({'id': row['asset_id'], 'name': row['name'], 'description': row['description'],
                              'created_at': row['asset_created_at'], 'latest_version': version, 'versions': [version]})
        return {'items': items, 'datasets': datasets, 'total': total, 'page': page, 'page_size': page_size,
                'pages': (total+page_size-1)//page_size, 'benchmarks': benchmarks,
                'invalid_dataset_ids': sorted(invalid_ids)}
