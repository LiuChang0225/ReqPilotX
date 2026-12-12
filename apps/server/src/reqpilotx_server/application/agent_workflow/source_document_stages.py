"""Source-bound intermediate results, independent of final graph publication.

The index contains the current stage artifacts that share a verified lineage.
Valid out-of-order outputs are retained as immutable stage versions, not failures.
"""
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
import hashlib
import json
import os

from reqpilotx_server.application.agent_workflow import source_requirement_baseline as core
from reqpilotx_server.infrastructure.storage_lock import acquire_file_lease

STAGES = {'compile-map': ('MAP', 'document-map.json'),
          'compile-items': ('ITEMS', 'source-requirement-baseline.json'),
          'compile-images': ('ITEMS', 'source-requirement-baseline.json'),
          'compile-decomposition': ('DECOMPOSITION', 'source-item-decomposition.json'),
          'compile-assessments': ('ASSESSMENT', 'source-item-assessments.json')}
_FILENAMES = dict(STAGES.values())
STAGE_NAMES = tuple(_FILENAMES)
_REVIEW_STAGES = {'DECOMPOSITION', 'ASSESSMENT'}
_ATTACHMENTS = {'table_previews': 'table-previews.json', 'review_rows': 'review-rows.json'}
_POINTER_FIELDS = {'stage', 'artifact_sha256', 'source_sha256', 'count', 'map_sha256',
                   'stage_version_id', 'current', 'pairing_status', 'retention_reason',
                   'baseline_sha256', 'decomposition_sha256', 'result_status'}


@contextmanager
def _stage_lock(root):
    # Distinct from task.lock: the native host already holds that lock at publish.
    # Only short local registration/read operations hold this lock, never a model.
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    with acquire_file_lease(root / 'stage.lock'):
        yield


def _read_json(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def _version_id(pointer):
    identity = ({key: pointer.get(key) for key in
        ('stage', 'source_sha256', 'artifact_sha256', 'file_sha256')} |
        {'table_previews_sha256': pointer.get('table_previews', {}).get('sha256')})
    if pointer['stage'] in _REVIEW_STAGES:
        identity.update({key: pointer.get(key) for key in ('map_sha256', 'baseline_sha256', 'decomposition_sha256')})
        identity['review_rows_sha256'] = pointer.get('review_rows', {}).get('sha256')
    return core.canonical_json_sha256(identity)


def _paired(mapping, items):
    return bool(mapping and items and mapping.get('source_sha256')
        and mapping.get('source_sha256') == items.get('source_sha256')
        and mapping.get('artifact_sha256') == mapping.get('map_sha256')
        and mapping.get('artifact_sha256') == items.get('map_sha256'))


def _lineage_gap(pointer, current):
    stage = pointer['stage']
    if stage == 'MAP':
        return None
    if not current.get('MAP'):
        return 'MAP_NOT_REGISTERED'
    if not _paired(current['MAP'], pointer):
        return 'MAP_MISMATCH'
    if stage == 'ITEMS':
        return None
    items = current.get('ITEMS')
    if not items:
        return 'ITEMS_NOT_REGISTERED'
    if pointer['baseline_sha256'] != items['artifact_sha256']:
        return 'BASELINE_MISMATCH'
    if stage == 'ASSESSMENT':
        decomposition = current.get('DECOMPOSITION')
        if pointer['decomposition_sha256'] != (decomposition['artifact_sha256'] if decomposition else ''):
            return 'DECOMPOSITION_MISMATCH' if decomposition else 'DECOMPOSITION_NOT_REGISTERED'
    return None


def _current(raw, source_sha256=None):
    result = {stage: {'stage': stage, **raw[stage]} for stage in STAGE_NAMES
        if isinstance(raw.get(stage), dict)
        and (not source_sha256 or raw[stage].get('source_sha256') == source_sha256)}
    for stage in STAGE_NAMES[1:]:
        if stage in result and _lineage_gap(result[stage], result):
            result.pop(stage)
    return result


def _status(pointer, current):
    pointer = dict(pointer)
    selected = current.get(pointer['stage'])
    is_current = bool(selected and _version_id(selected) == _version_id(pointer))
    if is_current:
        status = 'MAP_CURRENT' if pointer['stage'] == 'MAP' else 'PAIRED'
        reason = None
    else:
        status = 'RETAINED'
        reason = _lineage_gap(pointer, current) or (
            'SUPERSEDED' if selected or pointer['stage'] == 'MAP' else 'UNSELECTED')
    return {**pointer, 'stage_version_id': _version_id(pointer), 'current': is_current,
            'pairing_status': status, 'retention_reason': reason}


def _state(root):
    raw = _read_json(root / 'stage-results.json', {})
    history = _read_json(root / 'stage-history.json', {})
    task = _read_json(root / 'task.json', {})
    source_sha256 = task.get('source_sha256') or history.get('source_sha256')
    current = _current(raw, source_sha256)
    entries = {_version_id(p): p for p in history.get('entries', [])}
    # Older indexes have no history. Keep mismatched pointers visible as retained.
    for stage in STAGE_NAMES:
        if isinstance(raw.get(stage), dict):
            pointer = {'stage': stage, **raw[stage]}
            entries.setdefault(_version_id(pointer), pointer)
    return current, list(entries.values()), source_sha256


def stage_inventory(root):
    """One consistent projection; current and retained never imply acceptance."""
    root = Path(root)
    with _stage_lock(root):
        current, entries, _ = _state(root)
        projected = [_status(p, current) for p in entries]
        return {'current': {stage: _status({'stage': stage, **p}, current) for stage, p in current.items()},
                'retained': [p for p in projected if not p['current']]}


def public_stage(pointer):
    return {key: value for key, value in pointer.items() if key in _POINTER_FIELDS}


def stage_index(root):
    return stage_inventory(root)['current']


def _safe_file(workspace, relative):
    path = (workspace / relative).resolve(strict=True)
    if not path.is_relative_to(workspace):
        raise ValueError('Stage artifact escaped its workspace')
    return path


def _validate_raw(stage, raw):
    if stage in _REVIEW_STAGES:
        artifact = json.loads(raw)
        if not isinstance(artifact, dict):
            raise ValueError('Derived stage artifact must be an object')
        prefix = Path(_FILENAMES[stage]).stem
        digest = core.canonical_json_sha256({key: value for key, value in artifact.items()
                                            if key not in {'artifact_id', 'artifact_sha256'}})
        if (artifact.get('schema_version') != f'{prefix}/v1' or artifact.get('human_accepted') is not False
                or artifact.get('artifact_sha256') != digest or artifact.get('artifact_id') != f'{prefix}-{digest[:32]}'):
            raise ValueError('Derived stage artifact lost its compiled identity')
        return artifact
    cls = core.DocumentMapArtifactV1 if stage == 'MAP' else core.SourceRequirementBaselineArtifactV1
    return cls.model_validate_json(raw)


def _parent_row(parent):
    return {'source_record_id': parent.source_record_id, 'source_display_id': parent.source_display_id,
            'requirement_display_id': parent.requirement_display_id, 'label': parent.label,
            'pages': list(parent.pages), 'ancestor_path': list(parent.ancestor_path)}


def _decomposition_rows(artifact, baseline):
    scope = artifact['review_scope']
    authorized = set(scope['authorized_source_item_ids'])
    decided = set(scope['decided_source_item_ids'])
    rows = []
    for parent in baseline.records:
        parent_id = parent.source_record_id
        if parent_id not in authorized:
            continue
        disposition = artifact['dispositions'].get(parent_id, {})
        children = [{key: child[key] for key in ('singular_requirement_id', 'requirement_display_id',
                    'text', 'derivation_type', 'group_logic')} | {
                        'source_excerpts': [{'text': excerpt['text'], 'page': excerpt.get('page')}
                                            for excerpt in child['source_excerpts']]}
                    for child in artifact['records'].get(parent_id, [])]
        rows.append({**_parent_row(parent), 'action': disposition.get('action'),
                     'reason': disposition.get('reason'), 'scope_reviewed': parent_id in decided, 'children': children})
    return rows


def _assessment_rows(artifact, packet, baseline, decomposition):
    parents = {parent.source_record_id: parent for parent in baseline.records}
    by_parent = decomposition.get('records', {})
    children = {child['singular_requirement_id']: child
                for siblings in by_parent.values() for child in siblings}
    ordered_units = [unit_id for parent_id in parents
                     for unit_id in ([child['singular_requirement_id'] for child in by_parent.get(parent_id, [])] or [parent_id])]
    unit_order = {unit_id: index for index, unit_id in enumerate(ordered_units)}
    registry = packet['unit_registry']
    if registry.keys() - unit_order.keys():
        raise ValueError('Assessment units leave their retained source scope')
    rows = []
    for unit_id in sorted(registry, key=unit_order.__getitem__):
        parent = parents[registry[unit_id]['source_item_id']]
        row = _parent_row(parent)
        if child := children.get(unit_id):
            if child['source_item_id'] != parent.source_record_id:
                raise ValueError('Assessment unit changed its parent requirement')
            pages = sorted({item['page'] for item in child['source_excerpts'] if item.get('page')})
            row.update(requirement_display_id=child['requirement_display_id'], label=child['text'], pages=pages or row['pages'])
        elif unit_id != parent.source_record_id:
            raise ValueError('Assessment unit does not resolve to its retained requirement')
        record = artifact['records'].get(unit_id)
        evidence = []
        if record:
            for citation in record['evidence']:
                fact = artifact['evidence_catalog'][citation['fact_id']]
                location = fact.get('source_ref', {})
                evidence.append({'fact_id': citation['fact_id'], 'quote': citation['quote'],
                                 **{key: fact.get(key) for key in ('document_name', 'document_version', 'authority')},
                                 'page': (location.get('location') or {}).get('page_number') or location.get('page')})
        rows.append({**row, 'unit_id': unit_id, 'decision': record['decision'] if record else None,
                     'reason': record['reason'] if record else None,
                     'clarification_question': record['clarification_question'] if record else None, 'evidence': evidence})
    return rows


def _review_stage_metadata(workspace, path, stage, artifact, arguments):
    from reqpilotx_server.application.agent_workflow.source_item_analysis import validate_source_item_assessments
    from reqpilotx_server.application.agent_workflow.source_item_decomposition import validate_source_item_decomposition

    directory = Path(arguments['baseline_dir']) if stage == 'DECOMPOSITION' else path.parent / 'analysis-source'
    baseline_file = _safe_file(workspace, directory / _FILENAMES['ITEMS'])
    baseline = core.SourceRequirementBaselineArtifactV1.model_validate_json(baseline_file.read_bytes())
    if (baseline.source_sha256, baseline.artifact_sha256) != (artifact['source_sha256'], artifact['baseline_sha256']):
        raise ValueError('Derived stage does not match its exact source baseline')
    lineage = {'baseline_sha256': baseline.artifact_sha256, 'map_sha256': baseline.document_map_artifact_sha256}
    tables = json.loads(_safe_file(workspace, directory / 'table-previews.json').read_bytes())
    if stage == 'DECOMPOSITION':
        validate_source_item_decomposition(baseline, artifact, table_previews=tables)
        rows = _decomposition_rows(artifact, baseline)
    else:
        packet = json.loads(_safe_file(workspace, path.parent / 'analysis-packet.json').read_bytes())
        validate_source_item_assessments(packet, artifact)
        if artifact['packet_sha256'] != packet['packet_sha256']:
            raise ValueError('Assessment stage does not match its compiled packet')
        decomposition = {}
        if artifact['decomposition_sha256']:
            decomposition = json.loads(_safe_file(workspace, directory / _FILENAMES['DECOMPOSITION']).read_bytes())
            validate_source_item_decomposition(baseline, decomposition, table_previews=tables)
            if decomposition['artifact_sha256'] != artifact['decomposition_sha256']:
                raise ValueError('Assessment stage does not match its compiled decomposition')
        lineage['decomposition_sha256'] = artifact['decomposition_sha256']
        rows = _assessment_rows(artifact, packet, baseline, decomposition)
    return {**lineage, 'count': len(rows), 'result_status': artifact['status']}, json.dumps(rows, ensure_ascii=False, sort_keys=True).encode()


def _load_pointer(workspace, pointer):
    raw = _safe_file(workspace, pointer['path']).read_bytes()
    if hashlib.sha256(raw).hexdigest() != pointer['file_sha256']:
        raise ValueError('Stage artifact changed after publication')
    parsed = _validate_raw(pointer['stage'], raw)
    if pointer['stage'] in _REVIEW_STAGES:
        fields = ['source_sha256', 'artifact_sha256', 'baseline_sha256']
        if pointer['stage'] == 'ASSESSMENT':
            fields.append('decomposition_sha256')
        if any(parsed[key] != pointer[key] for key in fields) or not pointer.get('review_rows'):
            raise ValueError('Stage pointer does not match its compiled review')
    else:
        map_sha256 = parsed.artifact_sha256 if pointer['stage'] == 'MAP' else parsed.document_map_artifact_sha256
        if (parsed.source_sha256, parsed.artifact_sha256, map_sha256) != (
                pointer['source_sha256'], pointer['artifact_sha256'], pointer['map_sha256']):
            raise ValueError('Stage pointer does not match its artifact')
    attachments = {}
    for name in _ATTACHMENTS:
        if name in pointer:
            attachment = pointer[name]
            data = _safe_file(workspace, attachment['path']).read_bytes()
            if hashlib.sha256(data).hexdigest() != attachment['sha256']:
                raise ValueError('Stage attachment changed after publication')
            attachments[name] = data
    return raw, attachments


def _retain(workspace, pointer, raw, attachments):
    """Atomically keep the exact bytes before selecting a new current stage."""
    from reqpilotx_server.adapters.agents.native_task_runtime import _write_json
    version_id = _version_id(pointer)
    store = workspace / '.stage-artifacts'
    store.mkdir(parents=True, exist_ok=True, mode=0o700)
    store = store.resolve(strict=True)
    if not store.is_relative_to(workspace):
        raise ValueError('Stage versions escaped task workspace')
    target = store / version_id
    filename = _FILENAMES[pointer['stage']]
    retained = {key: value for key, value in pointer.items()
                if key not in {'current', 'pairing_status', 'retention_reason'}}
    retained.update(stage_version_id=version_id,
        producer_path=pointer.get('producer_path', pointer['path']),
        path=str((target / filename).relative_to(workspace)))
    for name, data in attachments.items():
        retained[name] = {'path': str((target / _ATTACHMENTS[name]).relative_to(workspace)),
                          'sha256': hashlib.sha256(data).hexdigest()}
    if not target.exists():
        with TemporaryDirectory(prefix='.pending-', dir=store) as temporary:
            pending = Path(temporary)
            for name, data in [(filename, raw), *[(_ATTACHMENTS[key], value) for key, value in attachments.items()]]:
                with (pending / name).open('xb') as stream:
                    os.chmod(stream.name, 0o600)
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
            _write_json(pending / 'stage.json', retained)
            pending.rename(target)
    _load_pointer(workspace, retained)
    return retained


def publish_stage(task_root, workspace, operation, arguments, source_sha256):
    if operation not in STAGES or not arguments.get('output_dir'):
        return None
    stage, filename = STAGES[operation]
    workspace = Path(workspace).resolve(strict=True)
    path = _safe_file(workspace, Path(arguments['output_dir']) / filename)
    raw = path.read_bytes()
    parsed = _validate_raw(stage, raw)
    artifact_source = parsed['source_sha256'] if stage in _REVIEW_STAGES else parsed.source_sha256
    if artifact_source != source_sha256:
        raise ValueError('Stage artifact belongs to another original')
    pointer = {'stage': stage, 'artifact_sha256': parsed['artifact_sha256'] if stage in _REVIEW_STAGES else parsed.artifact_sha256,
        'source_sha256': source_sha256, 'path': str(path.relative_to(workspace)),
        'file_sha256': hashlib.sha256(raw).hexdigest()}
    attachments = {}
    if stage in _REVIEW_STAGES:
        metadata, rows = _review_stage_metadata(workspace, path, stage, parsed, arguments)
        pointer.update(metadata)
        pointer['review_rows'] = {'sha256': hashlib.sha256(rows).hexdigest()}
        attachments['review_rows'] = rows
    else:
        pointer.update(count=len(parsed.nodes) if stage == 'MAP' else len(parsed.records),
                       map_sha256=parsed.artifact_sha256 if stage == 'MAP' else parsed.document_map_artifact_sha256)
    if stage not in _REVIEW_STAGES and (path.parent / 'table-previews.json').exists():
        tables = _safe_file(workspace, path.parent / 'table-previews.json')
        tables_raw = tables.read_bytes()
        attachments['table_previews'] = tables_raw
        pointer['table_previews'] = {'path': str(tables.relative_to(workspace)),
            'sha256': hashlib.sha256(tables_raw).hexdigest()}
    from reqpilotx_server.adapters.agents.native_task_runtime import _write_json
    root = Path(task_root)
    with _stage_lock(root):
        current, entries, pinned_source = _state(root)
        known_sources = {p.get('source_sha256') for p in entries if p.get('source_sha256')}
        if (pinned_source and pinned_source != source_sha256) or (not pinned_source and known_sources - {source_sha256}):
            raise ValueError('Stage task is bound to another original')
        history = {}
        for old in entries:
            if not old.get('stage_version_id'):
                try:
                    old = _retain(workspace, old, *_load_pointer(workspace, old))
                except (ValueError, OSError, KeyError):
                    # An already broken legacy pointer remains discoverable; do
                    # not discard a new valid local output because of that damage.
                    pass
            history[_version_id(old)] = old
        current = {key: history.get(_version_id(value), value) for key, value in current.items()}
        pointer = _retain(workspace, pointer, raw, attachments)
        history[_version_id(pointer)] = pointer
        if not _lineage_gap(pointer, current):
            current[stage] = pointer
            current = _current(current, source_sha256)
            for dependent in STAGE_NAMES[STAGE_NAMES.index(stage)+1:]:
                if dependent in current:
                    continue
                candidates = [p for p in history.values() if p['stage'] == dependent and not _lineage_gap(p, current)]
                # A single paired artifact can be restored. Multiple candidates
                # need an explicit publish rather than a clock or hash ordering.
                if len(candidates) != 1:
                    continue
                try:
                    _load_pointer(workspace, candidates[0])
                except (ValueError, OSError, KeyError):
                    continue
                current[dependent] = candidates[0]
        _write_json(root / 'stage-history.json', {'source_sha256': source_sha256, 'entries': list(history.values())})
        _write_json(root / 'stage-results.json', current)
        return _status(pointer, current)


def _select_stage(inventory, stage, *, artifact_sha256=None, stage_version_id=None):
    if stage not in _FILENAMES:
        raise ValueError('Unknown source document stage')
    current = inventory['current']
    if artifact_sha256 is None and stage_version_id is None:
        pointer = current.get(stage)
    else:
        candidates = [p for p in [*current.values(), *inventory['retained']]
            if p['stage'] == stage
            and (artifact_sha256 is None or p['artifact_sha256'] == artifact_sha256)
            and (stage_version_id is None or p['stage_version_id'] == stage_version_id)]
        if len(candidates) > 1:
            raise ValueError('Multiple retained versions match; select a stage_version_id')
        pointer = candidates[0] if candidates else None
    if pointer is None:
        raise ValueError('This stage has no matching current artifact; retained versions may be available')
    return pointer


def read_stage(root, stage, *, artifact_sha256=None, stage_version_id=None):
    inventory = stage_inventory(root)
    pointer = _select_stage(inventory, stage, artifact_sha256=artifact_sha256, stage_version_id=stage_version_id)
    workspace = (Path(root) / 'workspace').resolve(strict=True)
    raw, attachments = _load_pointer(workspace, pointer)
    if pointer['current']:
        for dependency in STAGE_NAMES[:STAGE_NAMES.index(stage)]:
            if dependency in inventory['current']:
                _load_pointer(workspace, inventory['current'][dependency])
    if stage in _REVIEW_STAGES:
        return pointer, {'rows': json.loads(attachments['review_rows'])}
    artifact = json.loads(raw)
    if stage == 'ITEMS' and 'table_previews' in attachments:
        previews = json.loads(attachments['table_previews'])
        for record in artifact['records']:
            if record.get('table_fragments'):
                wanted = {i for part in record['table_fragments'] for i in part['cell_ids']}
                wanted.update(record.get('shared_header_cell_ids', []))
                wanted.update(record.get('shared_table_cell_ids', []))
                cells = [cell for fragment in previews[record['logical_table_scope_id']]['fragments']
                         for cell in fragment['cells'] if cell['cell_id'] in wanted]
                record['source_text'] = '\n'.join(cell['text'] for cell in cells)
    return pointer, artifact


def read_workbench_stage(root, stage, *, artifact_sha256=None, stage_version_id=None):
    if stage not in {'MAP', 'ITEMS', 'ASSESSMENT'}:
        raise ValueError('This stage has no source workbench')
    inventory = stage_inventory(root)
    pointer = _select_stage(inventory, stage, artifact_sha256=artifact_sha256, stage_version_id=stage_version_id)
    workspace = (Path(root) / 'workspace').resolve(strict=True)
    raw, attachments = _load_pointer(workspace, pointer)
    if stage == 'MAP':
        return pointer, core.DocumentMapArtifactV1.model_validate_json(raw), None, json.loads(attachments.get('table_previews', b'{}')), None

    items = pointer
    reasoning = None
    if stage == 'ASSESSMENT':
        items = _select_stage(inventory, 'ITEMS', artifact_sha256=pointer['baseline_sha256'])
        decomposition = None
        if pointer['decomposition_sha256']:
            derived = _select_stage(inventory, 'DECOMPOSITION', artifact_sha256=pointer['decomposition_sha256'])
            derived_raw, _ = _load_pointer(workspace, derived)
            if derived['baseline_sha256'] != items['artifact_sha256']:
                raise ValueError('Assessment decomposition belongs to another item baseline')
            decomposition = json.loads(derived_raw)
        reasoning = {'assessments': json.loads(raw), 'decomposition': decomposition}
        raw, attachments = _load_pointer(workspace, items)

    mapping = inventory['current'].get('MAP')
    if not _paired(mapping, items):
        mapping = _select_stage(inventory, 'MAP', artifact_sha256=items['map_sha256'])
    if not _paired(mapping, items):
        raise ValueError('The item stage has no matching Map for this source')
    map_raw, map_attachments = _load_pointer(workspace, mapping)
    return (
        pointer, core.DocumentMapArtifactV1.model_validate_json(map_raw),
        core.SourceRequirementBaselineArtifactV1.model_validate_json(raw),
        json.loads(attachments.get('table_previews', map_attachments.get('table_previews', b'{}'))),
        reasoning,
    )


def stage_rows(stage, artifact):
    key = {'MAP': 'nodes', 'ITEMS': 'records'}.get(stage, 'rows')
    return artifact[key]


def analysis_policy(catalog, mode='AUTO'):
    available = bool(catalog.get('documents') or catalog.get('evidence_catalog') or catalog.get('evidence'))
    return {'mode': mode, 'status': 'AVAILABLE' if available and mode != 'SKIP' else 'SKIPPED',
        'reason': '' if available and mode != 'SKIP' else ('USER_SKIPPED' if mode == 'SKIP' else 'NO_INTERNAL_EVIDENCE')}
