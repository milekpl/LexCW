from __future__ import annotations

from flask import Blueprint, jsonify, request, current_app

from app.services.display_profile_service import DisplayProfileService
from app.services.dictionary_service import DictionaryService
from app.services.css_mapping_service import CSSMappingService
from app.utils.auth_decorators import require_auth

display_bp = Blueprint("display", __name__, url_prefix="/api/display-profiles")

@display_bp.route("", methods=["POST"])
@require_auth("profiles:write")
def create_profile():
    """
    Create a new display profile
    ---
    tags:
      - Display Profiles
    requestBody:
      required: true
      content:
        application/json:
          schema:
            type: object
            properties:
              profile_name:
                type: string
                description: Name of the display profile
                example: "Default Dictionary View"
              view_type:
                type: string
                description: Type of view (root-based, list, etc.)
                example: "root-based"
              elements:
                type: array
                description: Array of element configurations
                items:
                  type: object
                  properties:
                    lift_element:
                      type: string
                      description: LIFT element name
                      example: "lexical-unit"
                    display_order:
                      type: integer
                      description: Display order priority
                      example: 1
                    css_class:
                      type: string
                      description: CSS class to apply
                      example: "headword"
    responses:
      201:
        description: Profile created successfully
        content:
          application/json:
            schema:
              type: object
              properties:
                profile_id:
                  type: string
                  description: Unique identifier for the profile
                profile_name:
                  type: string
                  description: Name of the profile
                view_type:
                  type: string
                  description: Type of view
                elements:
                  type: array
                  description: Element configurations
      400:
        description: Invalid request data
    """
    service = DisplayProfileService()
    # Bug fix (e2e proposal #10): match the /api/profiles twin's error
    # contract — a missing/empty body and a duplicate name used to crash with
    # a 500 (request.json raises on non-JSON bodies; ValueError propagated
    # uncaught).
    data = request.get_json(silent=True)
    if not data:
        return jsonify({"error": "Request body is required"}), 400
    try:
        profile = service.create_profile(
            name=data.get('name') or data.get('profile_name', 'Unnamed Profile'),
            description=data.get('description'),
            elements=data.get('elements', []),
            custom_css=data.get('custom_css'),
            show_subentries=data.get('show_subentries', False),
            number_senses=data.get('number_senses', True),
            number_senses_if_multiple=data.get('number_senses_if_multiple', False)
        )
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(profile.to_dict()), 201

@display_bp.route("/<string:profile_id>", methods=["GET"])
@require_auth("profiles:read")
def get_profile(profile_id: str):
    """
    Get a display profile by ID
    ---
    tags:
      - Display Profiles
    parameters:
      - name: profile_id
        in: path
        required: true
        description: Unique identifier of the display profile
        schema:
          type: string
          example: "abc123-def456"
    responses:
      200:
        description: Profile retrieved successfully
        content:
          application/json:
            schema:
              type: object
              properties:
                profile_id:
                  type: string
                  description: Unique identifier for the profile
                profile_name:
                  type: string
                  description: Name of the profile
                view_type:
                  type: string
                  description: Type of view
                elements:
                  type: array
                  description: Element configurations
      404:
        description: Profile not found
    """
    service = DisplayProfileService()
    try:
        profile_id_int = int(profile_id)
    except ValueError:
        return jsonify({"error": "Invalid profile ID"}), 400
    
    profile = service.get_profile(profile_id_int)
    if not profile:
        return jsonify({"error": "Profile not found"}), 404
    return jsonify(profile.to_dict())

@display_bp.route("", methods=["GET"])
@require_auth("profiles:read")
def list_profiles():
    """
    List all display profiles
    ---
    tags:
      - Display Profiles
    responses:
      200:
        description: List of display profiles retrieved successfully
        content:
          application/json:
            schema:
              type: array
              items:
                type: object
                properties:
                  profile_id:
                    type: string
                    description: Unique identifier for the profile
                  profile_name:
                    type: string
                    description: Name of the profile
                  view_type:
                    type: string
                    description: Type of view
                  elements:
                    type: array
                    description: Element configurations
    """
    service = DisplayProfileService()
    profiles = service.list_profiles()
    return jsonify([p.to_dict() for p in profiles]), 200

@display_bp.route("/<string:profile_id>", methods=["PUT"])
@require_auth("profiles:write")
def update_profile(profile_id: str):
    """
    Update an existing display profile
    ---
    tags:
      - Display Profiles
    parameters:
      - name: profile_id
        in: path
        required: true
        description: Unique identifier of the display profile to update
        schema:
          type: string
          example: "abc123-def456"
    requestBody:
      required: true
      content:
        application/json:
          schema:
            type: object
            properties:
              profile_name:
                type: string
                description: Updated name of the display profile
                example: "Updated Dictionary View"
              elements:
                type: array
                description: Updated element configurations
                items:
                  type: object
                  properties:
                    lift_element:
                      type: string
                      description: LIFT element name
                      example: "lexical-unit"
                    display_order:
                      type: integer
                      description: Display order priority
                      example: 1
                    css_class:
                      type: string
                      description: CSS class to apply
                      example: "headword"
    responses:
      200:
        description: Profile updated successfully
        content:
          application/json:
            schema:
              type: object
              properties:
                profile_id:
                  type: string
                  description: Unique identifier for the profile
                profile_name:
                  type: string
                  description: Updated name of the profile
                view_type:
                  type: string
                  description: Type of view
                elements:
                  type: array
                  description: Updated element configurations
      400:
        description: Invalid request data
      404:
        description: Profile not found
    """
    service = DisplayProfileService()
    try:
        profile_id_int = int(profile_id)
    except ValueError:
        return jsonify({"error": "Invalid profile ID"}), 400
    
    update_data = request.json

    # Validate required fields
    if not update_data:
        return jsonify({"error": "Request data is required"}), 400

    try:
        profile = service.update_profile(
            profile_id_int,
            name=update_data.get('name') or update_data.get('profile_name'),
            description=update_data.get('description'),
            elements=update_data.get('elements'),
            custom_css=update_data.get('custom_css'),
            show_subentries=update_data.get('show_subentries'),
            number_senses=update_data.get('number_senses'),
            number_senses_if_multiple=update_data.get('number_senses_if_multiple')
        )
    except ValueError as e:
        if "not found" in str(e):
            return jsonify({"error": "Profile not found"}), 404
        return jsonify({"error": str(e)}), 400

    return jsonify(profile.to_dict())

@display_bp.route("/<string:profile_id>", methods=["DELETE"])
@require_auth("profiles:write")
def delete_profile(profile_id: str):
    """
    Delete a display profile
    ---
    tags:
      - Display Profiles
    parameters:
      - name: profile_id
        in: path
        required: true
        description: Unique identifier of the display profile to delete
        schema:
          type: string
          example: "abc123-def456"
    responses:
      200:
        description: Profile deleted successfully
        content:
          application/json:
            schema:
              type: object
              properties:
                success:
                  type: boolean
                  description: Operation success status
                  example: true
                message:
                  type: string
                  description: Confirmation message
                  example: "Profile deleted successfully"
      404:
        description: Profile not found
    """
    service = DisplayProfileService()
    try:
        profile_id_int = int(profile_id)
    except ValueError:
        return jsonify({"error": "Invalid profile ID"}), 400
    
    try:
        service.delete_profile(profile_id_int)
        return jsonify({"success": True, "message": "Profile deleted successfully"}), 200
    except ValueError as e:
        if "not found" in str(e):
            return jsonify({"error": "Profile not found"}), 404
        return jsonify({"error": str(e)}), 400

@display_bp.route("/entries/<string:entry_id>/preview")
@require_auth("profiles:read")
def preview_entry(entry_id: str):
    """
    Preview an entry with a specific display profile
    ---
    tags:
      - Display Profiles
      - Entry Preview
    parameters:
      - name: entry_id
        in: path
        required: true
        description: Unique identifier of the entry to preview
        schema:
          type: string
          example: "entry-123"
      - name: profile_id
        in: query
        required: true
        description: Unique identifier of the display profile to use for rendering
        schema:
          type: string
          example: "profile-456"
    responses:
      200:
        description: Entry preview generated successfully
        content:
          application/json:
            schema:
              type: object
              properties:
                success:
                  type: boolean
                  description: Operation success status
                  example: true
                entry_id:
                  type: string
                  description: ID of the previewed entry
                  example: "entry-123"
                profile_id:
                  type: string
                  description: ID of the display profile used
                  example: "profile-456"
                html:
                  type: string
                  description: HTML representation of the entry
                  example: "<div class='entry'>...</div>"
      400:
        description: Missing required parameters
      404:
        description: Entry or profile not found
      500:
        description: Internal server error during preview generation
    """
    profile_id = request.args.get("profile_id")
    if not profile_id:
        return jsonify({"error": "profile_id query parameter is required"}), 400

    # entry_id is passed straight to build_entry_by_id_query, which escapes it for
    # XQuery (quotes doubled) — so any id is accepted safely, including
    # space-containing GUIDs.
    service = current_app.injector.get(CSSMappingService)

    # Get the profile.
    # Bug fix (e2e proposal #10): the CSSMappingService store is a JSON-file
    # placeholder that no API endpoint ever writes to — profiles are created
    # in the DATABASE by both create endpoints (DisplayProfileService). A
    # lookup against the empty file store therefore 404'd for every real
    # profile, making the documented "preview an entry with a stored profile"
    # flow dead. Fall back to the DB (integer profile ids) before giving up.
    profile = service.get_profile(profile_id)
    if profile is None:
        try:
            from app.services.display_profile_service import DisplayProfileService

            profile = DisplayProfileService().get_profile(int(profile_id))
        except (TypeError, ValueError):
            profile = None
    if not profile:
        return jsonify({"error": "Profile not found"}), 404

    # Get the entry XML from the dictionary service
    dict_service = current_app.injector.get(DictionaryService)
    try:
        # Get the entry object first.
        # Bug fix (e2e proposal #10): get_entry RAISES NotFoundError for
        # missing entries (it never returns None), and the broad except below
        # turned that into a 500 — contradicting this endpoint's own swagger
        # ("404: Entry or profile not found"). Surface the documented 404.
        from app.utils.exceptions import NotFoundError

        try:
            entry = dict_service.get_entry(entry_id)
        except NotFoundError:
            return jsonify({"error": "Entry not found"}), 404
        if not entry:
            return jsonify({"error": "Entry not found"}), 404

        # Convert entry to XML for rendering using the LIFT parser
        from app.parsers.lift_parser import LIFTParser
        lift_parser = LIFTParser(validate=False)
        entry_xml = lift_parser.generate_lift_string([entry])

        if not entry_xml:
            return jsonify({"error": "Failed to generate entry XML"}), 500

        # Render the entry with the profile
        html_output = service.render_entry(entry_xml, profile, dict_service=dict_service)
        return jsonify({
            "success": True,
            "entry_id": entry_id,
            "profile_id": profile_id,
            "html": html_output
        })

    except Exception as e:
        current_app.logger.error("Failed to preview entry %s: %s", entry_id, e, exc_info=True)
        return jsonify({"error": "Failed to generate entry preview"}), 500


@display_bp.route("/templates", methods=["GET"])
@require_auth("profiles:read")
def list_style_templates():
    """List available CSS style templates."""
    try:
        templates = CSSMappingService.get_style_templates()
        return jsonify({"templates": templates})
    except Exception as e:
        current_app.logger.error(f"Error listing style templates: {e}")
        return jsonify({"error": "Internal server error"}), 500


@display_bp.route("/<string:profile_id>/apply-template", methods=["POST"])
@require_auth("profiles:write")
def apply_style_template(profile_id: str):
    """Apply a style template to a display profile."""
    try:
        data = request.get_json()
        if not data or "template_id" not in data:
            return jsonify({"error": "template_id is required"}), 400

        template_id = data["template_id"]
        service = DisplayProfileService()
        profile = service.apply_template(profile_id, template_id)

        if not profile:
            return jsonify({"error": "Profile or template not found"}), 404

        return jsonify(profile.to_dict())
    except Exception as e:
        current_app.logger.error(f"Error applying style template: {e}")
        return jsonify({"error": "Internal server error"}), 500


@display_bp.route("/validate-css", methods=["POST"])
@require_auth("profiles:read")
def validate_css():
    """Validate custom CSS syntax before saving a profile."""
    from app.api.display_profiles import validate_css_string
    data = request.get_json(silent=True) or {}
    custom_css = data.get("custom_css", "")

    if not custom_css or not custom_css.strip():
        return jsonify({"valid": True, "errors": [], "warnings": []})

    try:
        errors, warnings = validate_css_string(custom_css)
        return jsonify({
            "valid": len(errors) == 0,
            "errors": errors,
            "warnings": warnings,
        })
    except Exception as e:
        current_app.logger.error(f"Error validating CSS: {e}", exc_info=True)
        return jsonify({
            "valid": False,
            "errors": [{"message": f"Validation error: {str(e)}", "line": 0}],
            "warnings": [],
        })


@display_bp.route("/preview", methods=["POST"])
@require_auth("profiles:read")
def preview_profile():
    """Preview a profile configuration with a sample entry.

    Delegates to the shared, undecorated preview implementation (auth already
    happened here — no double authentication).
    """
    from app.api.display_profiles import preview_profile_impl

    return preview_profile_impl(request.get_json())