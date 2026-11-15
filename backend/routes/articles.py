'Related research articles (multiple per source: short name + title + link + BibTeX; located by auto-increment id, short name not unique). GET /api/articles?transient_id=X — list (public). POST /api/articles — add (login enough; source auto-recorded as the current account). PUT /api/articles/<id> — modify (admins only). DELETE /api/articles/<id> — delete (admins only).'
from flask import Blueprint, request, jsonify
from app import get_session, require_auth, require_admin, current_username
from models import Article

articles_bp = Blueprint('articles', __name__)


@articles_bp.route('', methods=['GET'])
def list_articles():
    sess = get_session()
    try:
        q = sess.query(Article)
        tid = request.args.get('transient_id')
        if tid:
            q = q.filter(Article.transient_id == tid)
        return jsonify([a.to_dict() for a in q.order_by(Article.id).all()])
    finally:
        sess.close()


@articles_bp.route('', methods=['POST'])
@require_auth
def create_article():
    body = request.get_json(force=True) or {}
    tid = (body.get('transient_id') or '').strip()
    name = (body.get('name') or '').strip()
    url = (body.get('url') or '').strip()
    if not tid or not name or not url:
        return {'error': 'transient_id / name / url are all required.'}, 400
    # Optional fields: title, BibTeX (empty string stored as None)
    title = (body.get('title') or '').strip() or None
    bibtex = (body.get('bibtex') or '').strip() or None
    sess = get_session()
    try:
        a = Article(transient_id=tid, name=name, url=url, title=title, bibtex=bibtex,
                    source=current_username())  # Web entry: the submitting account is auto-recorded
        sess.add(a)
        sess.commit()
        return jsonify(a.to_dict()), 201
    except Exception as e:
        sess.rollback()
        return {'error': str(e)}, 400
    finally:
        sess.close()


@articles_bp.route('/<int:aid>', methods=['PUT'])
@require_admin
def update_article(aid):
    body = request.get_json(force=True) or {}
    sess = get_session()
    try:
        a = sess.query(Article).filter(Article.id == aid).first()
        if not a:
            return {'error': 'Not found'}, 404
        if 'name' in body:
            name = (body['name'] or '').strip()
            if not name:
                return {'error': 'name is required.'}, 400
            a.name = name
        if 'url' in body:
            url = (body['url'] or '').strip()
            if not url:
                return {'error': 'url is required.'}, 400
            a.url = url
        # Optional fields can be edited or cleared (empty string → None)
        if 'title' in body:
            a.title = (body['title'] or '').strip() or None
        if 'bibtex' in body:
            a.bibtex = (body['bibtex'] or '').strip() or None
        sess.commit()
        return jsonify(a.to_dict())
    except Exception as e:
        sess.rollback()
        return {'error': str(e)}, 400
    finally:
        sess.close()


@articles_bp.route('/<int:aid>', methods=['DELETE'])
@require_admin
def delete_article(aid):
    sess = get_session()
    try:
        a = sess.query(Article).filter(Article.id == aid).first()
        if not a:
            return {'error': 'Not found'}, 404
        sess.delete(a)
        sess.commit()
        return {'status': 'deleted', 'id': aid}
    except Exception as e:
        sess.rollback()
        return {'error': str(e)}, 400
    finally:
        sess.close()
