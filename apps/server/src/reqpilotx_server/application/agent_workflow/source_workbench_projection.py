"""Project source-faithful Map and table artifacts for the shared source workbench."""

from copy import deepcopy

from reqpilotx_server.application.agent_workflow import source_requirement_baseline as core
from reqpilotx_server.application.agent_workflow.native_structure_bridge import _public_continuation
from reqpilotx_server.application.agent_workflow.source_item_workbench_metadata import numbering_findings


def project_workbench_tables(mapping, table_previews):
    output = deepcopy(table_previews)
    for table in mapping.logical_tables:
        if table.scope_id not in output:
            continue
        preview = output[table.scope_id]
        preview.update(schema_version='native-structure-table-preview/v1', artifact_id=mapping.native_artifact_id,
            title=table.title, presentation=core.document_map_table_presentation(table),
            summary={'fragment_count': len(preview['fragments']),
                     'row_count': sum(f['row_count'] for f in preview['fragments']),
                     'cell_count': sum(len(f['cells']) for f in preview['fragments'])})
    return output


def project_workbench_reference(mapping, *, page_count=None, feedback=(), continuation_message=''):
    tree = {'schema_version': 'native-document-structure-tree/v1', 'root_ids': list(mapping.root_node_ids),
            'nodes': [n.model_dump(mode='json', exclude={'ancestor_path'}) for n in mapping.nodes]}
    continuation = _public_continuation(feedbacks=[], proposal_decisions=[], handoffs=[], handoff_events=[], handoff_attempts=[], proposals=[])
    continuation.update(can_continue=False, advancement_allowed=False, evidence_state=mapping.evidence_state,
                        message=continuation_message)
    reference = {'schema_version': 'native-structure-reference-public/v1', 'availability': 'READY',
        'source_sha256': mapping.source_sha256, 'artifact_id': mapping.native_artifact_id,
        'artifact_status': 'WORKING', 'coverage_status': mapping.status, 'boundary_status': mapping.evidence_state,
        'workflow_step': 'DOCUMENT_STRUCTURE_RECOVERY', 'summary': {}, 'document_tree': tree,
        'logical_tables': [t.model_dump(mode='json') for t in mapping.logical_tables],
        'reading_projections': {}, 'page_ownership': [], 'main_document_sections': [],
        'structure_proposals': [], 'physical_table_dispositions': [], 'unresolved': [], 'implementation_findings': [],
        'visual_summary': {'page_count': page_count or max((p for n in mapping.nodes for p in n.pages), default=1),
                           'opened_page_count': 0, 'receipts': [], 'semantic_verification': 'NOT_CLAIMED'},
        'structure_projection': {'schema_version': 'native-structure-projection-state/v1', 'state': 'DRAFT',
            'base_artifact_id': mapping.native_artifact_id, 'projection_sha256': core.canonical_json_sha256(tree),
            'attempt_id': None, 'attempt_ordinal': None, 'affected_scope_ids': [], 'pending_rendered_scope_ids': [], 'validation_status': 'PASS'},
        'repeatability': {'status': 'NOT_RUN', 'stable_semantics': {}, 'refinements_applied': [], 'unresolved_not_settled_by_replay': [], 'quality_claim': 'NOT_CLAIMED'},
        'validation': {'status': 'PASS', 'checks': {}, 'quality_claim': 'SOURCE_BOUND_COMPILATION_ONLY'},
        'oracle_diagnostic': {'authority': 'NONE'}, 'activity': [], 'continuation': continuation,
        'feedbacks': [f for f in feedback if 'scope_id' in f],
        'feedback_capability': {'status': 'QUEUE_READY', 'agent_delivery': continuation['status'], 'message': continuation['message']}}
    reference['source_findings'] = numbering_findings(mapping)
    return reference
