from __future__ import annotations

import logging
from typing import Any, Dict

from flask import Blueprint, render_template, request, flash, redirect, url_for, current_app, jsonify, session
from flasgger import swag_from

from app.forms.settings_form import SettingsForm
from app.utils.auth_decorators import login_required, admin_required
from app.config_manager import ConfigManager
from app.services.dictionary_service import DictionaryService
from app.models.project_settings import ProjectSettings
from app.services.word_sketch import WordSketchClient
from app.api.word_sketch_api import get_ws_client

settings_bp = Blueprint('settings', __name__, url_prefix='/settings')
logger = logging.getLogger(__name__)


def _pre_destructive_backup(db_name: str | None, description: str) -> Dict[str, Any]:
    """Create a synchronous safety backup before a destructive operation.

    Returns a dict with keys:
      skipped   - True when no backup was attempted (no db name / DB absent)
      file_path - path of the created backup, or None
      error     - error message when the backup FAILED (caller must abort;
                  a failed backup must never precede data destruction)
    """
    result: Dict[str, Any] = {'skipped': True, 'file_path': None, 'error': None}
    if not db_name:
        return result
    try:
        from app.services.basex_backup_manager import BaseXBackupManager

        dict_svc = getattr(current_app, 'dict_service', None)
        if dict_svc is None and hasattr(current_app, 'injector'):
            try:
                dict_svc = current_app.injector.get(DictionaryService)
            except Exception:
                dict_svc = None
        connector = getattr(dict_svc, 'db_connector', None) if dict_svc else None
        if connector is None:
            result.update(skipped=False, error='No dictionary service/connector available')
            return result

        # Only back up databases that actually exist; a missing DB has
        # nothing to protect (and backup_database would fail on OPEN).
        try:
            connector.execute_command(f"OPEN {db_name}")
        except Exception as oe:
            logger.warning(
                "Pre-destructive backup skipped: cannot OPEN database '%s' "
                "(assumed absent): %s", db_name, oe,
            )
            return result

        manager = current_app.injector.get(BaseXBackupManager)
        backup = manager.backup_database(
            db_name, backup_type='manual', description=description
        )
        result.update(skipped=False, file_path=backup.file_path)
        logger.info("Pre-destructive safety backup created: %s", backup.file_path)
        return result
    except Exception as e:
        logger.error(
            'Pre-destructive backup FAILED for %s: %s', db_name, e, exc_info=True
        )
        result.update(skipped=False, error=str(e))
        return result


def _current_basex_db_name() -> str | None:
    """Best-effort lookup of the current project's BaseX database name."""
    try:
        ps = ProjectSettings.query.first()
        return getattr(ps, 'basex_db_name', None) if ps else None
    except Exception:
        return None


@settings_bp.route('/', methods=['GET', 'POST'])
@swag_from({'summary': 'Manage Project Settings', 'tags': ['Settings']})
def manage_settings() -> Any:
    """Displays and handles updates for project settings.

    Defensive: missing auxiliary services (DictionaryService) must not
    cause the page to raise an exception. If ranges cannot be loaded,
    the page will show the project wizard by default.
    """
    config_manager: ConfigManager = current_app.config_manager
    form = SettingsForm()

    if form.validate_on_submit():
        try:
            new_settings = form.to_dict()
            logger.info('Form submitted with data: %s', new_settings)
            
            # DEBUG: Specific logging for backup settings
            backup_settings = new_settings.get('backup_settings', {})
            logger.info('Backup Settings from Form: %s (Type: %s)', backup_settings, type(backup_settings))
            
            if not new_settings:
                logger.warning('Empty settings dictionary submitted')
                flash('No settings data received', 'warning')
                return redirect(url_for('settings.manage_settings'))
            
            saved = config_manager.update_current_settings(new_settings)

            # Push external service URLs to live instances
            try:
                lt_url = new_settings.get('languagetool_url')
                if lt_url:
                    from app.validators.languagetool_validator import LanguageToolValidator
                    from app.services.validation_cache_service import ValidationCacheService
                    vcs = getattr(current_app, 'injector', None) and current_app.injector.get(ValidationCacheService)
                    if vcs and hasattr(vcs, 'validators'):
                        for v in vcs.validators:
                            if isinstance(v, LanguageToolValidator):
                                v.set_server_url(lt_url)

                corpus_url = new_settings.get('corpus_url')
                if corpus_url and hasattr(current_app, 'lucene_corpus_client'):
                    current_app.lucene_corpus_client.set_base_url(corpus_url)

                ws_url = new_settings.get('wordsketch_url')
                if ws_url:
                    if hasattr(current_app, 'word_sketch_client'):
                        current_app.word_sketch_client.set_base_url(ws_url)
                    else:
                        from app.services.word_sketch import WordSketchClient
                        current_app.word_sketch_client = WordSketchClient(base_url=ws_url)
            except Exception as e:
                logger.warning('Failed to push service URLs to live instances: %s', e)

            # Log what ended up persisted for diagnostics
            try:
                logger.info('Project settings updated (request): %s', new_settings)
                logger.info('Project settings persisted (db): %s', getattr(saved, 'backup_settings', None))
            except Exception:
                logger.exception('Error while logging saved settings')
            # Update in-memory project list for immediate visibility in the UI
            try:
                current_app.config['PROJECT_SETTINGS'] = [s.serialization_dict for s in config_manager.get_all_settings()]
            except Exception:
                logger.debug('Could not update app.config PROJECT_SETTINGS')

            flash('Settings updated successfully!', 'success')
            return redirect(url_for('settings.manage_settings'))
        except Exception as e:
            logger.error('Error updating settings: %s', e, exc_info=True)
            flash(f'Error updating settings: {str(e)}', 'danger')
    
    elif request.method == 'GET':
        form.populate_from_config(config_manager)

    project_query = request.args.get('project')
    show_wizard = request.args.get('wizard', 'false').lower() == 'true'
    project_settings = None
    project_id = None

    if project_query:
        project_settings = config_manager.get_settings(project_query)
        if project_settings:
            current_settings = project_settings.serialization_dict
            current_settings['languagetool_url'] = getattr(project_settings, 'languagetool_url', 'http://localhost:8081') or 'http://localhost:8081'
            current_settings['corpus_url'] = getattr(project_settings, 'corpus_url', 'http://localhost:8082') or 'http://localhost:8082'
            current_settings['wordsketch_url'] = getattr(project_settings, 'wordsketch_url', 'http://localhost:8083') or 'http://localhost:8083'
            current_settings['embedding_model'] = getattr(project_settings, 'embedding_model', 'jinaai/jina-embeddings-v3') or 'jinaai/jina-embeddings-v3'
            current_settings['embedding_device'] = getattr(project_settings, 'embedding_device', 'cpu') or 'cpu'
            project_id = project_settings.id
        else:
            ps = ProjectSettings.query.first()
            current_settings = {
                'project_name': config_manager.get_project_name(),
                'source_language': config_manager.get_source_language(),
                'target_languages': config_manager.get_target_languages(),
                'backup_settings': getattr(config_manager, 'get_backup_settings', lambda: {})(),
                'basex_db_name': config_manager.get_setting('basex_db_name', 'dictionary'),
                'languagetool_url': getattr(ps, 'languagetool_url', 'http://localhost:8081') if ps else 'http://localhost:8081',
                'corpus_url': getattr(ps, 'corpus_url', 'http://localhost:8082') if ps else 'http://localhost:8082',
                'wordsketch_url': getattr(ps, 'wordsketch_url', 'http://localhost:8083') if ps else 'http://localhost:8083',
                'embedding_model': getattr(ps, 'embedding_model', 'jinaai/jina-embeddings-v3') if ps else 'jinaai/jina-embeddings-v3',
                'embedding_device': getattr(ps, 'embedding_device', 'cpu') if ps else 'cpu',
            }
    else:
        # Read external service URLs from ProjectSettings
        ps = ProjectSettings.query.first()
        current_settings = {
            'project_name': config_manager.get_project_name(),
            'source_language': config_manager.get_source_language(),
            'target_languages': config_manager.get_target_languages(),
            'backup_settings': getattr(config_manager, 'get_backup_settings', lambda: {})(),
            'basex_db_name': config_manager.get_setting('basex_db_name', 'dictionary'),
            'languagetool_url': getattr(ps, 'languagetool_url', 'http://localhost:8081') if ps else 'http://localhost:8081',
            'corpus_url': getattr(ps, 'corpus_url', 'http://localhost:8082') if ps else 'http://localhost:8082',
            'wordsketch_url': getattr(ps, 'wordsketch_url', 'http://localhost:8083') if ps else 'http://localhost:8083',
            'embedding_model': getattr(ps, 'embedding_model', 'jinaai/jina-embeddings-v3') if ps else 'jinaai/jina-embeddings-v3',
            'embedding_device': getattr(ps, 'embedding_device', 'cpu') if ps else 'cpu',
        }
        # Get the current project ID from the first project
        first_project = ProjectSettings.query.first()
        if first_project:
            project_id = first_project.id

    # Resolve ranges defensively so missing services do not crash the page
    ranges: Dict[str, Any] = {}
    try:
        dict_svc = getattr(current_app, 'dict_service', None)
        if dict_svc is None and hasattr(current_app, 'injector'):
            try:
                dict_svc = current_app.injector.get(DictionaryService)
            except Exception:
                dict_svc = None
        if dict_svc:
            ranges = dict_svc.get_lift_ranges() or {}
    except Exception as e:
        logger.debug('Could not load ranges via DictionaryService: %s', e)

    # NEW: Only show wizard if absolutely no projects exist.
    # Otherwise, even if ranges are empty, we are likely in a valid project that just needs initialization.
    all_projects = config_manager.get_all_settings()
    show_wizard = (not all_projects) or (show_wizard and not bool(ranges))

    return render_template('settings.html',
                           form=form,
                           title='Project Settings',
                           current_settings=current_settings,
                           show_wizard=show_wizard,
                           project_query=project_query,
                           spell_check_settings=current_settings.get('spell_check', {}),
                           project_id=project_id)


@settings_bp.route('/projects', methods=['GET'])
@swag_from({'summary': 'List projects', 'tags': ['Settings']})
def list_projects() -> Any:
    config_manager: ConfigManager = current_app.config_manager
    projects = config_manager.get_all_settings()
    return render_template('projects.html', projects=projects)


@settings_bp.route('/projects/create', methods=['POST'])
@swag_from({'summary': 'Create project', 'tags': ['Settings']})
def create_project() -> Any:
    config_manager: ConfigManager = current_app.config_manager
    try:
        dict_service: DictionaryService = current_app.injector.get(DictionaryService)
    except Exception:
        dict_service = None

    try:
        data = request.get_json() or request.form
        project_name = data.get('project_name')
        source_lang_code = data.get('source_language_code')
        source_lang_name = data.get('source_language_name')
        target_lang_code = data.get('target_language_code')
        target_lang_name = data.get('target_language_name')
        install_ranges = data.get('install_recommended_ranges', False)

        if not project_name or not source_lang_code:
            return jsonify({'success': False, 'error': 'Missing project_name or source_language_code'}), 400

        settings_json = {
            'source_language': {'code': source_lang_code, 'name': source_lang_name or source_lang_code},
            'target_languages': [{'code': target_lang_code or '', 'name': target_lang_name or ''}] if target_lang_code else []
        }
        settings = config_manager.create_settings(project_name, basex_db_name=None, settings_json=settings_json)
        
        # Create the BaseX database
        if dict_service and hasattr(dict_service, 'db_connector'):
            try:
                dict_service.db_connector.create_database(settings.basex_db_name)
            except Exception as e:
                # If database creation fails, we should probably rollback settings creation?
                # For now, just log and proceed (user can retry or delete)
                logger.error(f"Failed to create BaseX database {settings.basex_db_name}: {e}")
        
        if install_ranges and dict_service:
            # We need to ensure install_ranges runs against the NEW database.
            # install_recommended_ranges likely uses the default DB or current context.
            # We haven't set the request context to the new project yet.
            # We might need to manually pass the db_name if install_recommended_ranges supports it,
            # OR force a context switch.
            # Since we just created it, it's empty.
            try:
                # Assuming install_recommended_ranges uses the connector which uses g.project_db_name or similar.
                # But g.project_db_name is set from session, which isn't updated yet.
                # We can temporarily mock g or pass explicit DB.
                # DictionaryService.install_recommended_ranges doesn't seem to take db_name.
                # Let's check DictionaryService later. 
                # For now, let's leave it, but acknowledge it might install to 'dictionary' if we aren't careful.
                # Actually, BaseXConnector now checks g.project_db_name.
                # We can set g.project_db_name temporarily?
                from flask import g
                g.project_db_name = settings.basex_db_name
                dict_service.install_recommended_ranges()
            except Exception:
                logger.exception('Failed to install recommended ranges')

        return jsonify({'success': True}), 201
    except Exception as e:
        logger.error('Error creating project: %s', e)
        return jsonify({'success': False, 'error': str(e)}), 500


@settings_bp.route('/projects/<int:project_id>/select', methods=['GET', 'POST'])
@swag_from({'summary': 'Select project', 'tags': ['Settings']})
def select_project(project_id: int) -> Any:
    config_manager: ConfigManager = current_app.config_manager
    project = config_manager.get_settings_by_id(project_id)
    if not project:
        flash('Project not found', 'danger')
        return redirect(url_for('settings.list_projects'))
    
    session['project_id'] = project.id
    flash(f'Project "{project.project_name}" selected', 'success')
    
    next_url = request.args.get('next') or url_for('main.index')
    return redirect(next_url)


@settings_bp.route('/projects/<int:project_id>/delete', methods=['POST'])
@swag_from({'summary': 'Delete project', 'tags': ['Settings']})
@admin_required
def delete_project(project_id: int) -> Any:
    config_manager: ConfigManager = current_app.config_manager
    project = config_manager.get_all_settings()
    target = None
    for p in project:
        if p.id == project_id:
            target = p
            break
    if not target:
        return jsonify({'success': False, 'error': 'Project not found'}), 404
    try:
        # Capture DB name before deleting settings
        db_name = target.basex_db_name

        # Safety backup BEFORE any deletion (fix: data-loss review A2/A3).
        # A failed backup aborts the whole operation.
        backup_result = _pre_destructive_backup(
            db_name, f'pre-delete safety backup (project {target.project_name})'
        )
        if backup_result['error']:
            return jsonify({
                'success': False,
                'error': (
                    'Pre-deletion backup failed; project was NOT deleted: '
                    + backup_result['error']
                ),
            }), 500

        # Drop the BaseX database BEFORE removing the settings row (fix: data-loss
        # review A9). The previous order deleted the row first and only logged a
        # failed drop, leaving an orphaned database with no settings row pointing
        # at it while reporting success. Now a failed (or impossible) drop aborts
        # while the settings row is still intact, so the operation is retryable
        # and the database is never orphaned.
        #
        # backup_result['skipped'] is True only when there is no db_name or the
        # DB is absent (nothing to drop); otherwise the backup proved the DB
        # exists and a connector is available.
        db_was_present = not backup_result.get('skipped', True)
        if db_was_present:
            dict_service = current_app.injector.get(DictionaryService)
            db_connector = getattr(dict_service, 'db_connector', None) if dict_service else None
            if db_connector is None:
                logger.error(
                    "Cannot drop BaseX database '%s': no DictionaryService/db_connector "
                    "available; refusing to delete the project settings row (would orphan "
                    "the database).",
                    db_name,
                )
                return jsonify({
                    'success': False,
                    'error': (
                        'Dictionary service unavailable; project was NOT deleted to avoid '
                        'orphaning its database. Please retry.'
                    ),
                }), 500
            try:
                db_connector.drop_database(db_name)
            except Exception as e:
                logger.error("Failed to drop BaseX database %s: %s", db_name, e)
                return jsonify({
                    'success': False,
                    'error': f'Database drop failed; project was NOT deleted: {e}',
                }), 500

        # Database dropped (or confirmed absent) -> safe to remove the settings row.
        config_manager.delete_settings(target.project_name)

        return jsonify({'success': True}), 200
    except Exception as e:
        logger.error('Error deleting project: %s', e)
        return jsonify({'success': False, 'error': str(e)}), 500


@settings_bp.route('/drop-database', methods=['POST'])
@admin_required
@swag_from({
    'summary': 'Drop Database Content',
    'description': 'Drop all content from the dictionary database. This action cannot be undone.',
    'tags': ['Settings', 'Database'],
    'responses': {
        '200': {'description': 'Database content dropped successfully.'},
        '500': {'description': 'Error dropping database content.'}
    }
})
def drop_database():
    """Drop all content from the dictionary database."""
    try:
        data = request.get_json() or {}
        action = data.get('action', 'drop')
        
        dict_svc = getattr(current_app, 'dict_service', None)
        if dict_svc is None and hasattr(current_app, 'injector'):
            try:
                dict_svc = current_app.injector.get(DictionaryService)
            except Exception:
                dict_svc = None
        
        if not dict_svc:
            return jsonify({'success': False, 'error': 'Dictionary service not available'}), 500
        
        # Safety backup BEFORE dropping content (fix: data-loss review A2).
        db_name = _current_basex_db_name()
        backup_result = _pre_destructive_backup(
            db_name, f'pre-drop safety backup (action={action})'
        )
        if backup_result['error']:
            return jsonify({
                'success': False,
                'error': (
                    'Pre-drop backup failed; database was NOT dropped: '
                    + backup_result['error']
                ),
            }), 500
        
        if action == 'drop_ranges':
            # Drop the database and seed the recommended ranges back in —
            # drop_database_content() recreates it empty, so install_recommended_ranges()
            # can seed the minimal ranges on the clean slate without conflict.
            dict_svc.drop_database_content()
            try:
                dict_svc.install_recommended_ranges()
            except Exception as e:
                logger.error('Failed to install recommended ranges after drop: %s', e, exc_info=True)
                return jsonify({
                    'success': False,
                    'error': f'Database dropped but ranges installation failed: {e}'
                }), 500
            logger.info('Database dropped and recommended ranges installed')
        else:
            # Just drop the database content
            dict_svc.drop_database_content()
        
        logger.info('Database operation completed successfully: %s', action)
        return jsonify({
            'success': True,
            'message': f'Database {action} completed successfully',
            'safety_backup': backup_result.get('file_path'),
        })
    
    except Exception as e:
        logger.error('Error in database operation: %s', e, exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500


@settings_bp.route('/import-lift-replace', methods=['POST'])
@admin_required
@swag_from({
    'summary': 'Import LIFT file (replace mode)',
    'description': 'Replace the entire database with content from a LIFT file.',
    'tags': ['Settings', 'Import'],
    'responses': {
        '200': {'description': 'LIFT file imported successfully.'},
        '400': {'description': 'Invalid file or request.'},
        '500': {'description': 'Error importing LIFT file.'}
    }
})
def import_lift_replace():
    """Import LIFT file in replace mode."""
    # Validate upload
    if 'file' not in request.files:
        return jsonify({'success': False, 'error': 'No file provided'}), 400

    file = request.files['file']
    if file.filename == '' or not file.filename.lower().endswith('.lift'):
        return jsonify({'success': False, 'error': 'Invalid LIFT file'}), 400

    # Save the uploaded file temporarily
    import tempfile
    import os
    with tempfile.NamedTemporaryFile(delete=False, suffix='.lift') as temp_file:
        file.save(temp_file.name)
        temp_path = temp_file.name

    # Attempt import and ensure cleanup of temporary files
    ranges_temp_path = None
    try:
        dict_svc = getattr(current_app, 'dict_service', None)
        if dict_svc is None and hasattr(current_app, 'injector'):
            try:
                dict_svc = current_app.injector.get(DictionaryService)
            except Exception:
                dict_svc = None

        if not dict_svc:
            return jsonify({'success': False, 'error': 'Dictionary service not available'}), 500

        # Safety backup BEFORE replacing content (fix: data-loss review A2).
        db_name = _current_basex_db_name()
        backup_result = _pre_destructive_backup(
            db_name, 'pre-import-lift-replace safety backup'
        )
        if backup_result['error']:
            return jsonify({
                'success': False,
                'error': (
                    'Pre-import backup failed; database was NOT replaced: '
                    + backup_result['error']
                ),
            }), 500

        # If a ranges file was uploaded, save it and pass it to the import
        if 'ranges' in request.files and request.files['ranges'].filename:
            ranges_file = request.files['ranges']
            with tempfile.NamedTemporaryFile(delete=False, suffix='.lift-ranges') as ranges_temp:
                ranges_file.save(ranges_temp.name)
                ranges_temp_path = ranges_temp.name

        # Import in replace mode; pass ranges file path if provided
        count = dict_svc.import_lift(temp_path, mode='replace', ranges_path=ranges_temp_path)

        logger.info('LIFT file imported successfully: %d entries', count)
        return jsonify({
            'success': True,
            'count': count,
            'message': f'Imported {count} entries successfully',
            'safety_backup': backup_result.get('file_path'),
        })

    except Exception as e:
        logger.error('Error importing LIFT file: %s', e, exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500

    finally:
        # Clean up temp files
        try:
            os.unlink(temp_path)
        except Exception:
            pass
        if ranges_temp_path and os.path.exists(ranges_temp_path):
            try:
                os.unlink(ranges_temp_path)
            except Exception:
                pass


# B5 (data-loss/security review): the health-check endpoint makes server-side
# requests, so it must not be an unauthenticated SSRF probe. These guard it:
#  - a fixed allowlist of checkable services (client input can never select
#    anything beyond the three server-controlled branches below);
#  - a scheme guard so only http(s) URLs are ever fetched, even if a malicious
#    scheme (file://, gopher://, …) somehow lands in ProjectSettings.
ALLOWED_HEALTH_SERVICES = frozenset({'languagetool', 'corpus', 'wordsketch'})


def _safe_service_url(url):
    """Return *url* only if it uses the http(s) scheme, else None (B5)."""
    if not url or not isinstance(url, str):
        return None
    try:
        from urllib.parse import urlparse
        scheme = (urlparse(url).scheme or '').lower()
    except Exception:
        return None
    return url if scheme in ('http', 'https') else None


def _resolve_service_url(configured, default):
    """Pick a fetchable http(s) URL for a health check (B5).

    Returns ``(url, invalid)``. If a *configured* URL is present but uses a
    dangerous scheme, returns ``(None, True)`` so the caller reports
    'invalid-config' instead of fetching it. Falls back to *default* (a safe
    http(s) URL) when nothing is configured.
    """
    if configured:
        safe = _safe_service_url(configured)
        if safe is None:
            return None, True
        return safe, False
    return default, False


@settings_bp.route("/health-check", methods=["POST"])
@login_required
def health_check():
    """Check health of external services.

    B5 hardening: requires login; restricts the requested services to a fixed
    allowlist; and only ever fetches http(s) URLs, so neither an unauthenticated
    caller nor a malicious configured scheme can turn this into an SSRF probe.
    """
    import requests as http_requests
    from requests.exceptions import RequestException

    data = request.get_json() or {}
    requested = data.get('services') or ['languagetool', 'corpus', 'wordsketch']
    if not isinstance(requested, list):
        requested = []
    # B5: allowlist intersection — client input can never select a service
    # beyond the three known, server-controlled branches below.
    services = [s for s in requested if s in ALLOWED_HEALTH_SERVICES]

    ps = ProjectSettings.query.first()
    result = {}

    if 'languagetool' in services:
        url, invalid = _resolve_service_url(getattr(ps, 'languagetool_url', None), 'http://localhost:8081')
        if invalid:
            result['languagetool'] = {'status': 'invalid-config', 'error': 'URL must use http or https scheme'}
        else:
            try:
                resp = http_requests.get(f"{url.rstrip('/')}/v2/check", params={'language': 'en', 'text': 'test'}, timeout=5)
                result['languagetool'] = {'status': 'ok' if resp.ok else 'unhealthy'}
            except RequestException:
                result['languagetool'] = {'status': 'unhealthy'}

    if 'corpus' in services:
        client = getattr(current_app, 'lucene_corpus_client', None)
        if client:
            result['corpus'] = {'status': 'ok' if client.is_available() else 'unhealthy'}
        else:
            result['corpus'] = {'status': 'unavailable'}

    if 'wordsketch' in services:
        try:
            ws_client = get_ws_client()
            base = getattr(ws_client, 'base_url', None) if ws_client else None
            url, invalid = _resolve_service_url(base or getattr(ps, 'wordsketch_url', None), 'http://localhost:8083')
            if invalid:
                result['wordsketch'] = {'status': 'invalid-config', 'error': 'URL must use http or https scheme'}
            else:
                if not base:
                    ws_client = WordSketchClient(base_url=url)
                result['wordsketch'] = {'status': 'ok' if ws_client.is_available() else 'unhealthy'}
        except RequestException:
            result['wordsketch'] = {'status': 'unhealthy'}

    return jsonify(result)


@settings_bp.route("/api-keys", methods=["GET"])
@login_required
def manage_api_keys():
    """Display the API key management page.

    Session-only: this page mints credentials, so it is never reachable with one.
    """
    return render_template("settings/api_keys.html")


def register_blueprints(app) -> None:
    app.register_blueprint(settings_bp)
