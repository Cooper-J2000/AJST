'Tag index table (unified registration of primary/secondary tags). GET /api/tags — list (optional ?kind=main|sub filter; public, used by the home tag-distribution note). POST /api/tags — create (login required; description required). PUT /api/tags/<id> — update name/description/color (login required; renaming does not touch the tags/sub_tag arrays already stored in the transients table, only the index entry). POST /api/tags/register — internal: idempotently register missing entries from [{name, kind}] (login required). Transient writes (POST/PUT /api/transients) also auto-register unknown tags appearing in them (description left empty, calling register_tags()), ensuring the index covers every tag in use.'
from flask import Blueprint, request, jsonify
from app import get_session, require_auth
from models import Tag

tags_bp = Blueprint('tags', __name__)

TAG_KINDS = ('main', 'sub')


def register_tags(sess, names, kind):
    'Idempotently write tags from names not yet registered into the index table (description left empty). Adds only, does not commit.'
    if kind not in TAG_KINDS:
        return
    seen = set()
    for raw in names or []:
        name = str(raw).strip()
        if not name or name in seen:
            continue
        seen.add(name)
        exists = sess.query(Tag).filter(Tag.name == name, Tag.kind == kind).first()
        if not exists:
            sess.add(Tag(name=name, kind=kind))


@tags_bp.route('', methods=['GET'])
def list_tags():
    sess = get_session()
    try:
        q = sess.query(Tag)
        kind = (request.args.get('kind') or '').strip()
        if kind in TAG_KINDS:
            q = q.filter(Tag.kind == kind)
        tags = q.order_by(Tag.kind, Tag.name).all()
        return jsonify([t.to_dict() for t in tags])
    finally:
        sess.close()


@tags_bp.route('', methods=['POST'])
@require_auth
def create_tag():
    body = request.get_json(force=True)
    if not body or not (body.get('name') or '').strip():
        return {'error': 'name is required'}, 400
    name = body['name'].strip()
    kind = (body.get('kind') or 'main').strip()
    if kind not in TAG_KINDS:
        return {'error': f'kind must be one of {TAG_KINDS}'}, 400
    description = (body.get('description') or '').strip()
    if not description:
        return {'error': 'description is required (a new tag requires a text description)'}, 400
    sess = get_session()
    try:
        existing = sess.query(Tag).filter(Tag.name == name, Tag.kind == kind).first()
        if existing:
            return {'error': f'Tag "{name}" ({kind}) already exists'}, 409
        tag = Tag(name=name, kind=kind, description=description,
                  color=body.get('color'))
        sess.add(tag)
        sess.commit()
        return jsonify(tag.to_dict()), 201
    except Exception as e:
        sess.rollback()
        return {'error': str(e)}, 400
    finally:
        sess.close()


@tags_bp.route('/<int:tag_id>', methods=['PUT'])
@require_auth
def update_tag(tag_id):
    "Update a tag index entry (name/description/color). Renaming only changes the index entry: what hangs in the transients table's stored tags/sub_tag arrays are name strings, which are not updated in sync (old names on existing sources remain unregistered and can be re-registered)."
    body = request.get_json(force=True) or {}
    sess = get_session()
    try:
        tag = sess.query(Tag).filter(Tag.id == tag_id).first()
        if not tag:
            return {'error': 'Not found'}, 404
        if 'name' in body:
            new_name = (body['name'] or '').strip()
            if not new_name:
                return {'error': 'name is required.'}, 400
            if len(new_name) > 64:
                return {'error': 'name length must not exceed 64 characters'}, 400
            if new_name != tag.name:
                dup = sess.query(Tag).filter(
                    Tag.name == new_name, Tag.kind == tag.kind,
                    Tag.id != tag.id).first()
                if dup:
                    return {'error': f'Tag "{new_name}" ({tag.kind}) already exists'}, 409
                tag.name = new_name
        if 'description' in body:
            tag.description = (body['description'] or '').strip() or None
        if 'color' in body:
            tag.color = (body['color'] or '').strip() or None
        sess.commit()
        return jsonify(tag.to_dict())
    except Exception as e:
        sess.rollback()
        return {'error': str(e)}, 400
    finally:
        sess.close()


@tags_bp.route('/<int:tag_id>', methods=['DELETE'])
@require_auth
def delete_tag(tag_id):
    'Delete an index entry (does not affect same-named tag strings already attached to sources)'
    sess = get_session()
    try:
        tag = sess.query(Tag).filter(Tag.id == tag_id).first()
        if not tag:
            return {'error': 'Not found'}, 404
        sess.delete(tag)
        sess.commit()
        return {'status': 'deleted', 'id': tag_id}
    except Exception as e:
        sess.rollback()
        return {'error': str(e)}, 400
    finally:
        sess.close()


@tags_bp.route('/register', methods=['POST'])
@require_auth
def register_tags_api():
    body = request.get_json(force=True) or {}
    items = body.get('tags') or []
    if not isinstance(items, list):
        return {'error': 'tags must be a list of {name, kind}'}, 400
    sess = get_session()
    try:
        for item in items:
            if isinstance(item, dict):
                register_tags(sess, [item.get('name')], item.get('kind'))
        sess.commit()
        return {'status': 'ok'}
    except Exception as e:
        sess.rollback()
        return {'error': str(e)}, 400
    finally:
        sess.close()
