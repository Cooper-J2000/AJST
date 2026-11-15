'Admin maintenance backend API (admins only). GET /api/admin/users — user list. POST /api/admin/users — add a regular user {username, password}. PUT /api/admin/users/<id> — modify a regular user {username?, password?}. DELETE /api/admin/users/<id> — delete a regular user.'
from flask import Blueprint, request, jsonify, session
from app import get_session, require_admin
from models import User

admin_bp = Blueprint('admin', __name__)


def _get_user(sess, uid):
    return sess.query(User).filter(User.id == uid).first()


@admin_bp.route('/users', methods=['GET'])
@require_admin
def list_users():
    sess = get_session()
    try:
        users = sess.query(User).order_by(User.id).all()
        return jsonify([u.to_dict() for u in users])
    finally:
        sess.close()


@admin_bp.route('/users', methods=['POST'])
@require_admin
def create_user():
    body = request.get_json(force=True)
    username = (body.get('username') or '').strip()
    password = body.get('password') or ''
    if not username or not password:
        return {'error': 'username and password are required.'}, 400
    if len(username) > 64:
        return {'error': 'username is too long.'}, 400
    sess = get_session()
    try:
        if sess.query(User).filter(User.username == username).first():
            return {'error': f"Username {username} already exists"}, 409
        # The admin backend only creates regular users; the admin account is fixed as admin
        user = User(username=username, role='user')
        user.set_password(password)
        sess.add(user)
        sess.commit()
        return jsonify(user.to_dict()), 201
    except Exception as e:
        sess.rollback()
        return {'error': str(e)}, 400
    finally:
        sess.close()


@admin_bp.route('/users/<int:uid>', methods=['PUT'])
@require_admin
def update_user(uid):
    body = request.get_json(force=True)
    sess = get_session()
    try:
        user = _get_user(sess, uid)
        if not user:
            return {'error': 'Not found'}, 404
        if user.role == 'admin':
            return {'error': 'Admin accounts cannot be modified via the backend.'}, 403
        if 'username' in body:
            new_name = (body.get('username') or '').strip()
            if not new_name:
                return {'error': 'username is required.'}, 400
            clash = sess.query(User).filter(
                User.username == new_name, User.id != uid).first()
            if clash:
                return {'error': f"Username {new_name} already exists"}, 409
            user.username = new_name
        if 'password' in body:
            new_pwd = body.get('password') or ''
            if not new_pwd:
                return {'error': 'password is required.'}, 400
            user.set_password(new_pwd)
        sess.commit()
        return jsonify(user.to_dict())
    except Exception as e:
        sess.rollback()
        return {'error': str(e)}, 400
    finally:
        sess.close()


@admin_bp.route('/users/<int:uid>', methods=['DELETE'])
@require_admin
def delete_user(uid):
    sess = get_session()
    try:
        user = _get_user(sess, uid)
        if not user:
            return {'error': 'Not found'}, 404
        if user.role == 'admin':
            return {'error': 'Admin accounts cannot be deleted.'}, 403
        sess.delete(user)
        sess.commit()
        return {'status': 'deleted', 'id': uid}
    except Exception as e:
        sess.rollback()
        return {'error': str(e)}, 400
    finally:
        sess.close()
