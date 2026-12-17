"""
API routes for the dictionary application.
These routes provide JSON-based endpoints for frontend integration.

NOTE: This blueprint ('additional_api') serves only the no-trailing-slash
`/api/entries` list variant. The former `/entries/<entry_id>`, `/ranges` and
`/ranges/<range_type>` routes here were dead shadows (identical rules owned by
api.entries.* and ranges.* blueprints registered earlier) and were removed.
"""
from __future__ import annotations

import logging

from flask import Blueprint, request, jsonify, current_app

from ..services.dictionary_service import DictionaryService

# Create blueprint
api_bp = Blueprint('additional_api', __name__, url_prefix='/api')
logger = logging.getLogger(__name__)




@api_bp.route('/entries')
def list_entries():
    """List entries with pagination and sorting."""
    try:
        limit = request.args.get('limit', 10, type=int)
        offset = request.args.get('offset', 0, type=int)
        sort_by = request.args.get('sort_by', 'lexical_unit', type=str)
        sort_order = request.args.get('sort_order', 'asc', type=str)
        filter_text = request.args.get('filter_text', None, type=str)
        
        # Validate parameters
        if limit <= 0:
            limit = 100
        elif limit > 25000:
            limit = 25000
        if offset < 0:
            offset = 0
        if sort_order.lower() not in ['asc', 'desc']:
            sort_order = 'asc'
        
        dict_service = current_app.injector.get(DictionaryService)
        entries, total = dict_service.list_entries(
            limit=limit, 
            offset=offset, 
            sort_by=sort_by, 
            sort_order=sort_order, 
            filter_text=filter_text
        )

        # Convert entries to dictionaries for JSON response
        entry_dicts = []
        for entry in entries:
            if hasattr(entry, 'to_dict'):
                entry_dicts.append(entry.to_dict())
            # Skip non-Entry objects silently

        return jsonify({
            'entries': entry_dicts,
            'total': total,
            'total_count': total,  # Add for compatibility
            'limit': limit,
            'offset': offset
        })
        
    except Exception as e:
        logger.error(f"Error listing entries: {e}", exc_info=True)
        return jsonify({'error': str(e)}), 500
