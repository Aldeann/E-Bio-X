from flask import request, jsonify, current_app
from flask_jwt_extended import jwt_required, get_jwt_identity
from sqlalchemy import or_, text
from werkzeug.utils import secure_filename
from src.models.material import Material, material_courses
from src.models.material_section import MaterialSection
from src.models.material_content import MaterialContent
from src.models.material_file import MaterialFile
from src.models.material_progress import MaterialProgress
from src.models.material_student_state import MaterialStudentState
from src.models.material_bookmark import MaterialBookmark
from src.models.student_note import StudentNote
from src.models.student_answer import StudentAnswer
from src.models.user import User
from src.models.course import Course
from src.models.enrollment import Enrollment
from src.config.database import db
from src.services.learning_analytics_service import (
    log_activity, mark_content_viewed, student_can_access_material,
    student_accessible_materials)
from src.services import storage_service
from datetime import datetime
from dotenv import load_dotenv
import traceback
import os
import uuid
import re
import random
import json

load_dotenv()

ALLOWED_EXTENSIONS = {'pdf', 'docx', 'doc', 'txt', 'jpg', 'jpeg', 'png', 'webp', 'mp4'}
MAX_FILE_SIZE = 40 * 1024 * 1024  # 40 MB per file

REQUIRED_FIELDS = ['title', 'description', 'phase', 'topic', 'learning_objectives']


def _get_current_user():
    user_id = get_jwt_identity()
    return User.query.get(user_id) if user_id else None


def _is_owner(material, user):
    return material.teacher_id == user.id


def _is_course_teacher(material, user):
    linked_ids = {c.id for c in (material.course_links or [])}
    if material.course_id:
        linked_ids.add(material.course_id)
    if not linked_ids:
        return False
    return Course.query.filter(
        Course.id.in_(linked_ids), Course.teacher_id == user.id
    ).first() is not None


def _can_manage(material, user):
    if user.role == 'admin' or _is_owner(material, user):
        return True
    return user.role == 'teacher' and _is_course_teacher(material, user)


def _can_view_detail(material, user):
    if user.role == 'student':
        return material.status == 'published'
    return True


def _can_student_access(material, user):
    # Delegates to the service so there is ONE access rule. This used to
    # return True for any material with no course link, which made such a
    # material visible to every student in the school; see
    # learning_analytics_service.student_can_access_material.
    return student_can_access_material(user, material)


def _is_enrolled(course, user):
    return Enrollment.query.filter_by(student_id=user.id, course_id=course.id).first() is not None


def _parse_course_ids(data):
    course_ids = data.get('course_ids')
    if course_ids is not None:
        if isinstance(course_ids, str):
            try:
                course_ids = [int(x) for x in course_ids.split(',') if x.strip()]
            except ValueError:
                return None
        elif isinstance(course_ids, list):
            course_ids = [int(x) for x in course_ids if str(x).isdigit()]
        else:
            return None
        return list(dict.fromkeys(course_ids))
    return None


def _resolve_owned_course_ids(user, course_ids):
    if course_ids is None:
        return None
    query = Course.query.filter(Course.id.in_(course_ids))
    if user.role != 'admin':
        query = query.filter(Course.teacher_id == user.id)
    return [c.id for c in query.all()]


def _allowed_file(filename):
    if not filename:
        return False
    ext = filename.rsplit('.', 1)[-1].lower() if '.' in filename else ''
    return ext in ALLOWED_EXTENSIONS


def _matches_signature(file, ext):
    """Verify the real file content matches the claimed extension (magic bytes)."""
    try:
        head = file.read(16)
        file.seek(0)
    except Exception:
        return False
    if not head:
        return False
    if ext == 'pdf':
        return head.startswith(b'%PDF')
    if ext in ('docx', 'doc'):
        # OOXML/ZIP container magic (doc, docx) or legacy OLE (doc)
        return head.startswith(b'PK\x03\x04') or head.startswith(b'\xd0\xcf\x11\xe0')
    if ext == 'txt':
        # allow any printable-ish text; reject binary nulls
        return b'\x00' not in head[:16]
    if ext == 'png':
        return head.startswith(b'\x89PNG\r\n\x1a\n')
    if ext in ('jpg', 'jpeg'):
        return head.startswith(b'\xff\xd8\xff')
    if ext == 'webp':
        return head.startswith(b'RIFF') and head[8:12] == b'WEBP'
    if ext == 'mp4':
        # MP4 boxes start with a 4-byte size followed by 'ftyp'
        return len(head) >= 12 and head[4:8] == b'ftyp'
    return False


def _upload_folder():
    folder = current_app.config.get('UPLOAD_FOLDER')
    if not folder:
        folder = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), 'uploads')
    return folder


def _read_capped(file, max_size):
    """Stream the upload into memory enforcing the size limit BEFORE
    anything is stored permanently."""
    head = file.read(16)
    buf = bytearray(head)
    while True:
        chunk = file.read(1024 * 1024)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > max_size:
            return None
    return bytes(buf)


def _save_uploaded_file(file, teacher_id):
    ext = file.filename.rsplit('.', 1)[-1].lower() if '.' in file.filename else ''
    if not _matches_signature(file, ext):
        return None, 'Konten file tidak sesuai dengan tipe yang diizinkan'
    try:
        file.seek(0)
    except Exception:
        pass
    data = _read_capped(file, MAX_FILE_SIZE)
    if data is None:
        return None, 'Ukuran file melebihi batas maksimal 40MB'

    original_name = secure_filename(file.filename) or 'file'
    key = storage_service.object_key('materials', teacher_id, original_name)
    try:
        storage_service.put_bytes(key, data, storage_service.content_type_for(original_name))
    except storage_service.StorageError as e:
        print('Storage upload failed:', e)
        return None, 'Gagal mengunggah file ke storage'

    unique_name = key.rsplit('/', 1)[-1]
    return {
        'name': unique_name,
        'key': key,
        'size': len(data),
        'url': storage_service.public_url(key),
    }, None


def _student_progress_map(user, material_ids):
    if not material_ids:
        return {}
    rows = MaterialProgress.query.filter(
        MaterialProgress.student_id == user.id,
        MaterialProgress.material_id.in_(material_ids),
    ).all()
    result = {}
    for r in rows:
        result.setdefault(r.material_id, set()).add(r.section_id)
    return result


def _student_progress_info(material, done_section_ids):
    total = len(material.sections)
    done = len(done_section_ids)
    percentage = round((done / total) * 100) if total else 0
    return {
        'completed': done,
        'total': total,
        'percentage': percentage,
        'finished': total > 0 and done >= total,
    }


def _serialize_material_list(material, include_analytics=False, student_progress=None):
    description = material.description or material.content
    is_interactive = material.file_url is None
    item = {
        'id': material.id,
        'title': material.title,
        'description': description,
        'file_url': storage_service.out_url(material.file_url),
        'course': material.course.name if material.course else None,
        'course_id': material.course_id,
        'courses': [c.name for c in material.course_links],
        'course_ids': [c.id for c in material.course_links],
        'subject': material.subject,
        'phase': material.phase,
        'class_level': material.class_level,
        'topic': material.topic,
        'difficulty': material.difficulty,
        'estimated_time': material.estimated_time,
        'thumbnail_url': storage_service.out_url(material.thumbnail_url),
        'status': material.status,
        'category': 'interactive' if is_interactive else 'file',
        'teacher_id': material.teacher_id,
        'uploaded_at': material.uploaded_at.isoformat() if material.uploaded_at else None,
        'created_at': material.uploaded_at.isoformat() if material.uploaded_at else None,
        'updated_at': material.updated_at.isoformat() if material.updated_at else None,
        'section_count': len(material.sections),
        'content_count': sum(len(s.contents) for s in material.sections),
    }
    if student_progress is not None:
        item['student_progress'] = student_progress
    if include_analytics:
        stats = _compute_analytics(material)
        item.update(stats)
    return item


def _serialize_content(content, include_answers=True):
    # Deep-copy: pembersihan kunci jawaban (pop) tidak boleh memutasi objek
    # JSON yang sama dengan yang ter-track di session DB.
    data = json.loads(json.dumps(content.data)) if isinstance(content.data, dict) else {}
    if not include_answers:
        data.pop('correct_answer', None)
        if content.type == 'quiz' and isinstance(data.get('questions'), list):
            for q in data['questions']:
                if isinstance(q, dict):
                    q.pop('correct_answer', None)
                    q.pop('answer', None)  # tipe matching
        elif content.type == 'diagram':
            # Siswa mendapat titik tanpa label benar, plus daftar label acak
            # untuk dicocokkan (mencegah contekan saat membaca materi).
            points = data.get('points') or []
            if points:
                data['points'] = [
                    {'id': p.get('id'), 'x': p.get('x'), 'y': p.get('y')}
                    for p in points if isinstance(p, dict)
                ]
                labels = [p.get('label') for p in points if isinstance(p, dict) and p.get('label')]
                random.shuffle(labels)
                data['labels'] = labels
    # Re-sign storage URLs untuk blok yang dikonsumsi browser agar signed URLs
    # tidak pernah kedaluwarsa di klien (image, video, pdf, link, diagram).
    if content.type in ('image', 'video', 'pdf', 'link', 'diagram') and data.get('url'):
        data['url'] = storage_service.out_url(data['url']) or data['url']
    return {
        'id': content.id,
        'type': content.type,
        'data': data,
        'position': content.position,
    }


def _serialize_material_detail(material, include_answers=True, include_analytics=False):
    sections = []
    for section in material.sections:
        sections.append({
            'id': section.id,
            'title': section.title,
            'position': section.position,
            'contents': [_serialize_content(c, include_answers) for c in section.contents],
        })

    result = {
        'id': material.id,
        'title': material.title,
        'description': material.description or material.content,
        'content': material.content,
        'file_url': storage_service.out_url(material.file_url),
        'subject': material.subject,
        'phase': material.phase,
        'class_level': material.class_level,
        'topic': material.topic,
        'learning_objectives': material.learning_objectives,
        'introduction': material.introduction,
        'learning_guide': material.learning_guide,
        'learning_needs': material.learning_needs,
        'book_references': material.book_references,
        'estimated_time': material.estimated_time,
        'difficulty': material.difficulty,
        'thumbnail_url': storage_service.out_url(material.thumbnail_url),
        'status': material.status,
        'course_id': material.course_id,
        'courses': [c.name for c in material.course_links],
        'course_ids': [c.id for c in material.course_links],
        'teacher_id': material.teacher_id,
        'teacher_name': material.teacher.name if material.teacher else None,
        'uploaded_at': material.uploaded_at.isoformat() if material.uploaded_at else None,
        'created_at': material.uploaded_at.isoformat() if material.uploaded_at else None,
        'updated_at': material.updated_at.isoformat() if material.updated_at else None,
        'sections': sections,
        'files': [
            {
                'id': f.id,
                'original_name': f.original_name,
                'file_name': f.file_name,
                'file_size': f.file_size,
                'file_type': f.file_type,
                'file_url': storage_service.out_url(f.file_url),
            }
            for f in material.files
        ],
    }
    if include_analytics:
        result['analytics'] = _compute_analytics(material)
    return result


def _compute_analytics(material):
    section_ids = [s.id for s in material.sections]
    total_sections = len(section_ids)
    rows = []
    if total_sections > 0:
        rows = MaterialProgress.query.filter(
            MaterialProgress.material_id == material.id
        ).all()

    students_map = {}
    for row in rows:
        if row.student_id not in students_map:
            students_map[row.student_id] = set()
        students_map[row.student_id].add(row.section_id)

    student_names = {}
    for sid in students_map:
        student = User.query.get(sid)
        student_names[sid] = student.name if student else 'Siswa'

    students_count = len(students_map)

    if total_sections == 0 or students_count == 0:
        completion = 0.0
    else:
        completion = sum(
            (len(secs) / total_sections) * 100 for secs in students_map.values()
        ) / students_count

    students_list = [
        {
            'student_id': sid,
            'name': student_names[sid],
            'completed': len(secs),
            'total': total_sections,
            'percentage': round((len(secs) / total_sections) * 100, 1) if total_sections else 0,
        }
        for sid, secs in students_map.items()
    ]

    return {
        'students': students_count,
        'completion_percentage': round(completion, 1),
        'students_list': students_list,
        # Level materi: deklarasi guru/seed di kiri, hasil pengukuran dari set
        # diagnostik di kanan. Terukur TIDAK menimpa deklarasi.
        'difficulty_declared': material.difficulty,
        'difficulty_observed': _observed_level(material.id),
        # Berapa soal diagnostik yang sudah disetujui per bagian, supaya guru
        # tahu bagian mana yang belum punya sampel pengukuran.
        'section_diagnostics': [
            {'section_id': s.id, 'title': s.title, 'position': s.position,
             'diagnostic_count': count}
            for (s, count) in _section_diagnostic_counts(material)
        ],
    }


def _observed_level(material_id):
    """Tingkat materi terukur dari set diagnostik (impor lokal, pola sama
    dengan service analitik: jangan seret model PracticeAnswer saat import)."""
    from src.services import question_difficulty_service as qds
    return qds.material_level_observed(material_id)


def _section_diagnostic_counts(material):
    from src.services import student_practice_service as spractice
    sections = sorted(material.sections or [], key=lambda s: s.position or 0)
    counts = spractice.diagnostic_count_map([s.id for s in sections])
    return [(s, counts.get(s.id, 0)) for s in sections]


# ============================================================
# CREATE MATERIAL
# ============================================================

@jwt_required()
def upload_material():
    if request.is_json:
        return _create_material_json()
    return _create_material_form()


def _create_material_json():
    user = _get_current_user()
    if not user:
        return jsonify({'error': 'User not found'}), 404
    if user.role not in ('teacher', 'admin'):
        return jsonify({'error': 'Hanya guru yang dapat membuat materi'}), 403

    data = request.get_json(silent=True) or {}
    for field in REQUIRED_FIELDS:
        if not data.get(field):
            return jsonify({'error': f'{field.replace("_", " ").capitalize()} wajib diisi'}), 400

    try:
        course_id = data.get('course_id')
        if course_id is not None:
            course_id = int(course_id)

        course_ids = _parse_course_ids(data)
        if 'course_ids' in data and course_ids is None:
            return jsonify({'error': 'course_ids harus berupa daftar id kelas'}), 400
        owned = _resolve_owned_course_ids(user, course_ids)
        if course_ids and not owned:
            return jsonify({'error': 'Kelas tidak ditemukan atau bukan milik Anda'}), 400

        if course_id is None and owned:
            course_id = owned[0]

        material = Material(
            title=data['title'].strip(),
            description=data.get('description', '').strip(),
            subject=data.get('subject') or None,
            phase=data['phase'].strip(),
            class_level=data.get('class_level') or None,
            topic=data['topic'].strip(),
            learning_objectives=data['learning_objectives'].strip(),
            introduction=(data.get('introduction') or '').strip() or None,
            learning_guide=(data.get('learning_guide') or '').strip() or None,
            learning_needs=(data.get('learning_needs') or '').strip() or None,
            book_references=(data.get('book_references') or '').strip() or None,
            estimated_time=data.get('estimated_time') or None,
            difficulty=data.get('difficulty') or None,
            thumbnail_url=data.get('thumbnail_url') or None,
            status=data.get('status') if data.get('status') in ('draft', 'published') else 'draft',
            course_id=course_id,
            teacher_id=user.id,
            content=data.get('description', '').strip(),
            updated_at=datetime.utcnow(),
        )
        db.session.add(material)
        db.session.flush()
        if owned:
            linked = Course.query.filter(Course.id.in_(owned)).all()
            material.course_links.extend(linked)
        db.session.commit()
        return jsonify({
            'message': 'Materi berhasil dibuat',
            'material': _serialize_material_detail(material, include_analytics=True),
        }), 201
    except Exception as e:
        db.session.rollback()
        traceback.print_exc()
        return jsonify({'error': f'Gagal membuat materi: {str(e)}'}), 500


def _create_material_form():
    title = request.form.get('title')
    content = request.form.get('content')
    try:
        course_id = int(request.form.get('course_id'))
    except (TypeError, ValueError):
        return jsonify({'error': 'course_id harus berupa angka'}), 400

    file = request.files.get('file')

    if not all([title, course_id, file]):
        return jsonify({'error': 'Title, course_id, and file are required'}), 400

    user = _get_current_user()
    if not user:
        return jsonify({'error': 'User not found'}), 404
    if user.role not in ('teacher', 'admin'):
        return jsonify({'error': 'Hanya guru yang dapat membuat materi'}), 403

    course = Course.query.get(course_id)
    if not course:
        return jsonify({'error': 'Kelas tidak ditemukan'}), 404
    if user.role != 'admin' and str(course.teacher_id) != str(user.id):
        return jsonify({'error': 'Kelas bukan milik Anda'}), 403

    if not _allowed_file(file.filename):
        return jsonify({'error': 'Tipe file tidak diizinkan'}), 400

    saved, err = _save_uploaded_file(file, user.id)
    if err:
        return jsonify({'error': err}), 400

    try:
        new_material = Material(
            title=title,
            content=content,
            course_id=course.id,
            file_url=saved['url'],
            teacher_id=user.id,
            status='published',
            uploaded_at=datetime.utcnow()
        )
        db.session.add(new_material)
        db.session.commit()

        db.session.add(MaterialFile(
            material_id=new_material.id,
            original_name=file.filename,
            file_name=saved['name'],
            file_size=saved['size'],
            file_type=file.filename.rsplit('.', 1)[-1].lower() if '.' in file.filename else '',
            file_url=saved['url'],
        ))
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        storage_service.delete_key(saved['key'])
        traceback.print_exc()
        return jsonify({"error": "Gagal menyimpan file"}), 500

    return jsonify({
        'message': 'Material uploaded',
        'material': {
            'id': new_material.id,
            'title': new_material.title,
            'file_url': storage_service.out_url(new_material.file_url)
        }
    }), 201


# ============================================================
# READ MATERIAL
# ============================================================

@jwt_required()
def get_all_material():
    user = _get_current_user()
    if not user:
        return jsonify({'error': 'User not found'}), 404

    if user.role == 'admin':
        materials = Material.query.all()
        return jsonify([_serialize_material_list(m) for m in materials]), 200
    elif user.role == 'teacher':
        materials = Material.query.filter_by(teacher_id=user.id).all()
        return jsonify([_serialize_material_list(m, include_analytics=True) for m in materials]), 200
    else:
        # One source of truth for "which materials are this student's",
        # so an unlinked material cannot slip into another class's list.
        materials = student_accessible_materials(user)
        progress_map = _student_progress_map(user, [m.id for m in materials])
        return jsonify([
            _serialize_material_list(
                m,
                student_progress=_student_progress_info(m, progress_map.get(m.id, set())),
            )
            for m in materials
        ]), 200


@jwt_required()
def get_material_by_id(material_id):
    user = _get_current_user()
    if not user:
        return jsonify({'error': 'User not found'}), 404

    material = Material.query.get(material_id)
    if not material:
        return jsonify({'error': 'Material not found'}), 404

    if not _can_view_detail(material, user):
        return jsonify({'error': 'Materi belum dipublikasikan'}), 403

    if user.role == 'student':
        if not _can_student_access(material, user):
            return jsonify({'error': 'Materi hanya untuk kelas yang diikuti'}), 403
        return jsonify(_serialize_material_detail(material, include_answers=False)), 200

    include_answers = user.role == 'admin' or _is_owner(material, user)
    return jsonify(_serialize_material_detail(
        material,
        include_answers=include_answers,
        include_analytics=include_answers,
    )), 200


@jwt_required()
def get_material_by_course(course_id):
    user = _get_current_user()
    if not user:
        return jsonify({'error': 'User not found'}), 404

    course = Course.query.get(course_id)
    if not course:
        return jsonify({'error': 'Kelas tidak ditemukan'}), 404

    if user.role == 'student':
        if not _is_enrolled(course, user):
            return jsonify({'error': 'Anda bukan anggota kelas ini'}), 403
    elif user.role == 'teacher':
        if str(course.teacher_id) != str(user.id):
            return jsonify({'error': 'Anda tidak berhak mengelola kelas ini'}), 403
    elif user.role != 'admin':
        return jsonify({'error': 'Akses ditolak'}), 403

    materials = Material.query.outerjoin(
        material_courses, Material.id == material_courses.c.material_id
    ).filter(
        or_(Material.course_id == course_id, material_courses.c.course_id == course_id)
    ).all()
    materials = list({m.id: m for m in materials}.values())

    if user.role == 'student':
        materials = [m for m in materials if m.status == 'published']

    progress_map = {}
    if user.role == 'student':
        progress_map = _student_progress_map(user, [m.id for m in materials])

    result = []
    for material in materials:
        result.append(_serialize_material_list(
            material,
            student_progress=_student_progress_info(material, progress_map.get(material.id, set())),
        ))

    return jsonify({
        'message': 'Materials retrieved successfully',
        'data': result,
    }), 200


# DEPRECATED (audit 14.8): gunakan /api/teacher/analytics/materials/<id>
@jwt_required()
def get_material_analytics(material_id):
    user = _get_current_user()
    if not user:
        return jsonify({'error': 'User not found'}), 404

    material = Material.query.get(material_id)
    if not material:
        return jsonify({'error': 'Material not found'}), 404

    if not _can_manage(material, user):
        return jsonify({'error': 'Anda tidak berhak mengakses materi ini'}), 403

    return jsonify({
        'id': material.id,
        'title': material.title,
        'analytics': _compute_analytics(material),
    }), 200


# ============================================================
# UPDATE / DELETE MATERIAL
# ============================================================

@jwt_required()
def update_material(material_id):
    user = _get_current_user()
    if not user:
        return jsonify({'error': 'User not found'}), 404

    material = Material.query.get(material_id)
    if not material:
        return jsonify({'error': 'Material not found'}), 404

    if not _can_manage(material, user):
        return jsonify({'error': 'Anda hanya dapat mengubah materi milik sendiri'}), 403

    data = request.get_json(silent=True) or {}
    editable = ['title', 'description', 'subject', 'phase', 'class_level', 'topic',
                'learning_objectives', 'introduction', 'learning_guide',
                'learning_needs', 'book_references', 'estimated_time', 'difficulty', 'thumbnail_url']

    for field in editable:
        if field in data and data[field] is not None:
            setattr(material, field, str(data[field]).strip())

    if 'course_ids' in data:
        course_ids = _parse_course_ids(data)
        if course_ids is None:
            return jsonify({'error': 'course_ids harus berupa daftar id kelas'}), 400
        owned = _resolve_owned_course_ids(user, course_ids)
        if course_ids and not owned:
            return jsonify({'error': 'Kelas tidak ditemukan atau bukan milik Anda'}), 400
        material.course_links = Course.query.filter(Course.id.in_(owned)).all() if owned else []
        if 'course_id' not in data and material.course_links:
            material.course_id = material.course_links[0].id

    material.updated_at = datetime.utcnow()
    if not material.content:
        material.content = material.description

    db.session.commit()
    return jsonify({
        'message': 'Materi berhasil diperbarui',
        'material': _serialize_material_detail(material, include_analytics=True),
    }), 200


@jwt_required()
def delete_material(material_id):
    user = _get_current_user()
    if not user:
        return jsonify({'error': 'User not found'}), 404

    material = Material.query.get(material_id)
    if not material:
        return jsonify({'error': 'Material not found'}), 404

    if not _can_manage(material, user):
        return jsonify({'error': 'Anda hanya dapat menghapus materi milik sendiri'}), 403

    stored_urls = [material.file_url]
    if material.thumbnail_url:
        stored_urls.append(material.thumbnail_url)
    stored_urls += [f.file_url for f in material.files]
    # deduplicate — initial file_url may also appear as a MaterialFile row
    deduped, seen = [], set()
    for u in stored_urls:
        if u and u not in seen:
            deduped.append(u)
            seen.add(u)
    stored_urls = deduped

    try:
        # The real MySQL schema keeps every FK to materials/material_sections
        # as ON DELETE RESTRICT and most child tables have no ORM cascade,
        # so a bare session.delete() dies with an IntegrityError once any
        # analytics/state/forum row exists. Clean up explicitly first.
        params = {'mid': material_id}
        detach_stmts = [
            # quizzes survive as standalone assessments instead of being destroyed
            text("""UPDATE quizzes SET material_id = NULL, section_id = NULL
                    WHERE material_id = :mid
                       OR section_id IN (SELECT id FROM material_sections WHERE material_id = :mid)"""),
            # forum threads stay attached to the course only
            text("""UPDATE forums SET material_id = NULL, lesson_id = NULL
                    WHERE material_id = :mid
                       OR lesson_id IN (SELECT id FROM material_sections WHERE material_id = :mid)"""),
            text("UPDATE quiz_explanations SET recommended_material_id = NULL, source_material_id = NULL "
                 "WHERE recommended_material_id = :mid OR source_material_id = :mid"),
            text("UPDATE topic_knowledge SET source_material_id = NULL WHERE source_material_id = :mid"),
        ]
        purge_stmts = [
            'learning_activities', 'learning_sessions', 'material_bookmarks',
            'material_file_texts', 'material_progress', 'material_student_state',
            'recommendations', 'student_answers', 'student_content_track',
            'student_notes', 'video_progress', 'material_courses',
        ]
        for stmt in detach_stmts:
            db.session.execute(stmt, params)
        for table in purge_stmts:
            db.session.execute(text(f"DELETE FROM {table} WHERE material_id = :mid"), params)

        db.session.delete(material)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Failed to delete material {material_id}: {e}")
        return jsonify({'error': 'Gagal menghapus materi karena masih ada data terkait'}), 500

    # metadata committed -> now remove the stored objects; failures are
    # reported back instead of being silently swallowed
    warnings = []
    for url in stored_urls:
        try:
            if not storage_service.delete_url(url):
                key = storage_service.resolve_key(url)
                if key and storage_service.active_provider() != 'local':
                    warnings.append(key)
        except Exception as e:
            print('Failed to delete stored object:', e)
            warnings.append(storage_service.resolve_key(url) or str(url))

    resp = {'message': 'Material deleted successfully'}
    if warnings:
        resp['storage_warning'] = 'Sebagian file tidak dapat dihapus dari storage: ' + ', '.join(warnings)
    return jsonify(resp), 200


# ============================================================
# PUBLISH / UNPUBLISH
# ============================================================

@jwt_required()
def publish_material(material_id):
    user = _get_current_user()
    if not user:
        return jsonify({'error': 'User not found'}), 404

    material = Material.query.get(material_id)
    if not material:
        return jsonify({'error': 'Material not found'}), 404

    if not _can_manage(material, user):
        return jsonify({'error': 'Anda tidak berhak mempublish materi ini'}), 403

    data = request.get_json(silent=True) or {}
    requested = data.get('status')
    if requested in ('draft', 'published'):
        material.status = requested
    else:
        material.status = 'draft' if material.status == 'published' else 'published'

    material.updated_at = datetime.utcnow()
    db.session.commit()

    return jsonify({
        'message': f'Materi berhasil {"dipublikasikan" if material.status == "published" else "disimpan sebagai draft"}',
        'status': material.status,
    }), 200


# ============================================================
# SECTIONS
# ============================================================

@jwt_required()
def create_section(material_id):
    user = _get_current_user()
    if not user:
        return jsonify({'error': 'User not found'}), 404

    material = Material.query.get(material_id)
    if not material:
        return jsonify({'error': 'Material not found'}), 404

    if not _can_manage(material, user):
        return jsonify({'error': 'Anda hanya dapat mengubah materi milik sendiri'}), 403

    data = request.get_json(silent=True) or {}
    title = (data.get('title') or '').strip()
    if not title:
        return jsonify({'error': 'Judul section wajib diisi'}), 400

    max_pos = max([s.position for s in material.sections], default=-1)
    section = MaterialSection(
        material_id=material.id,
        title=title,
        position=max_pos + 1,
    )
    db.session.add(section)
    db.session.commit()

    return jsonify({'message': 'Section berhasil dibuat', 'section': {
        'id': section.id, 'title': section.title, 'position': section.position, 'contents': [],
    }}), 201


@jwt_required()
def update_section(section_id):
    user = _get_current_user()
    if not user:
        return jsonify({'error': 'User not found'}), 404

    section = MaterialSection.query.get(section_id)
    if not section:
        return jsonify({'error': 'Section not found'}), 404

    if not _can_manage(section.material, user):
        return jsonify({'error': 'Anda hanya dapat mengubah materi milik sendiri'}), 403

    data = request.get_json(silent=True) or {}
    if 'title' in data and data['title'] is not None:
        title = str(data['title']).strip()
        if not title:
            return jsonify({'error': 'Judul section wajib diisi'}), 400
        section.title = title
    if 'position' in data and data['position'] is not None:
        section.position = int(data['position'])

    db.session.commit()
    return jsonify({'message': 'Section berhasil diperbarui', 'section': {
        'id': section.id, 'title': section.title, 'position': section.position,
    }}), 200


@jwt_required()
def delete_section(section_id):
    user = _get_current_user()
    if not user:
        return jsonify({'error': 'User not found'}), 404

    section = MaterialSection.query.get(section_id)
    if not section:
        return jsonify({'error': 'Section not found'}), 404

    if not _can_manage(section.material, user):
        return jsonify({'error': 'Anda hanya dapat mengubah materi milik sendiri'}), 403

    material = section.material
    db.session.delete(section)
    db.session.commit()

    for i, s in enumerate(sorted(material.sections, key=lambda x: x.position)):
        s.position = i
    db.session.commit()

    return jsonify({'message': 'Section berhasil dihapus'}), 200


@jwt_required()
def reorder_sections(material_id):
    user = _get_current_user()
    if not user:
        return jsonify({'error': 'User not found'}), 404

    material = Material.query.get(material_id)
    if not material:
        return jsonify({'error': 'Material not found'}), 404

    if not _can_manage(material, user):
        return jsonify({'error': 'Anda hanya dapat mengubah materi milik sendiri'}), 403

    data = request.get_json(silent=True) or {}
    section_ids = data.get('section_ids') or []
    section_map = {s.id: s for s in material.sections}

    for i, sid in enumerate(section_ids):
        section = section_map.get(int(sid))
        if section:
            section.position = i

    db.session.commit()
    return jsonify({'message': 'Urutan section berhasil diperbarui'}), 200


# ============================================================
# CONTENT BLOCKS
# ============================================================

@jwt_required()
def create_content(section_id):
    user = _get_current_user()
    if not user:
        return jsonify({'error': 'User not found'}), 404

    section = MaterialSection.query.get(section_id)
    if not section:
        return jsonify({'error': 'Section not found'}), 404

    if not _can_manage(section.material, user):
        return jsonify({'error': 'Anda hanya dapat mengubah materi milik sendiri'}), 403

    data = request.get_json(silent=True) or {}
    block_type = data.get('type')
    block_data = data.get('data') or {}
    allowed_types = ['text', 'heading', 'image', 'video', 'pdf', 'link', 'box', 'question', 'quiz', 'diagram']

    if block_type not in allowed_types:
        return jsonify({'error': f'Tipe komponen "{block_type}" tidak dikenal'}), 400

    max_pos = max([c.position for c in section.contents], default=-1)
    content = MaterialContent(
        section_id=section.id,
        type=block_type,
        data=block_data,
        position=max_pos + 1,
    )
    db.session.add(content)
    db.session.commit()

    return jsonify({
        'message': 'Komponen berhasil ditambahkan',
        'content': _serialize_content(content),
    }), 201


@jwt_required()
def update_content(content_id):
    user = _get_current_user()
    if not user:
        return jsonify({'error': 'User not found'}), 404

    content = MaterialContent.query.get(content_id)
    if not content:
        return jsonify({'error': 'Content not found'}), 404

    if not _can_manage(content.section.material, user):
        return jsonify({'error': 'Anda hanya dapat mengubah materi milik sendiri'}), 403

    data = request.get_json(silent=True) or {}
    if 'type' in data and data['type']:
        allowed_types = ['text', 'heading', 'image', 'video', 'pdf', 'link', 'box', 'question', 'quiz', 'diagram']
        if data['type'] not in allowed_types:
            return jsonify({'error': f'Tipe komponen "{data["type"]}" tidak dikenal'}), 400
        content.type = data['type']
    if 'data' in data and isinstance(data['data'], dict):
        content.data = data['data']

    db.session.commit()
    return jsonify({
        'message': 'Komponen berhasil diperbarui',
        'content': _serialize_content(content),
    }), 200


@jwt_required()
def delete_content(content_id):
    user = _get_current_user()
    if not user:
        return jsonify({'error': 'User not found'}), 404

    content = MaterialContent.query.get(content_id)
    if not content:
        return jsonify({'error': 'Content not found'}), 404

    if not _can_manage(content.section.material, user):
        return jsonify({'error': 'Anda hanya dapat mengubah materi milik sendiri'}), 403

    section = content.section
    db.session.delete(content)
    db.session.commit()

    for i, c in enumerate(sorted(section.contents, key=lambda x: x.position)):
        c.position = i
    db.session.commit()

    return jsonify({'message': 'Komponen berhasil dihapus'}), 200


@jwt_required()
def reorder_contents(section_id):
    user = _get_current_user()
    if not user:
        return jsonify({'error': 'User not found'}), 404

    section = MaterialSection.query.get(section_id)
    if not section:
        return jsonify({'error': 'Section not found'}), 404

    if not _can_manage(section.material, user):
        return jsonify({'error': 'Anda hanya dapat mengubah materi milik sendiri'}), 403

    data = request.get_json(silent=True) or {}
    content_ids = data.get('content_ids') or []
    content_map = {c.id: c for c in section.contents}

    for i, cid in enumerate(content_ids):
        content = content_map.get(int(cid))
        if content:
            content.position = i

    db.session.commit()
    return jsonify({'message': 'Urutan komponen berhasil diperbarui'}), 200


# ============================================================
# DUPLICATION (section & blok)
# ============================================================

@jwt_required()
def duplicate_content(content_id):
    user = _get_current_user()
    if not user:
        return jsonify({'error': 'User not found'}), 404

    content = MaterialContent.query.get(content_id)
    if not content:
        return jsonify({'error': 'Content not found'}), 404

    if not _can_manage(content.section.material, user):
        return jsonify({'error': 'Anda hanya dapat mengubah materi milik sendiri'}), 403

    section = content.section
    old_pos = content.position

    # Geser posisi blok setelah posisi salinan agar urutan tetap rapi
    for c in section.contents:
        if c.position > old_pos:
            c.position += 1

    copy = MaterialContent(
        section_id=section.id,
        type=content.type,
        data=json.loads(json.dumps(content.data)) if content.data is not None else None,
        position=old_pos + 1,
    )
    db.session.add(copy)
    db.session.commit()

    return jsonify({
        'message': 'Komponen berhasil diduplikasi',
        'content': _serialize_content(copy),
    }), 201


@jwt_required()
def duplicate_section(section_id):
    user = _get_current_user()
    if not user:
        return jsonify({'error': 'User not found'}), 404

    section = MaterialSection.query.get(section_id)
    if not section:
        return jsonify({'error': 'Section not found'}), 404

    if not _can_manage(section.material, user):
        return jsonify({'error': 'Anda hanya dapat mengubah materi milik sendiri'}), 403

    material = section.material
    old_pos = section.position

    for s in material.sections:
        if s.position > old_pos:
            s.position += 1

    copy = MaterialSection(
        material_id=material.id,
        title=section.title,
        position=old_pos + 1,
    )
    db.session.add(copy)
    db.session.flush()

    for c in sorted(section.contents, key=lambda x: x.position):
        db.session.add(MaterialContent(
            section_id=copy.id,
            type=c.type,
            data=json.loads(json.dumps(c.data)) if c.data is not None else None,
            position=c.position,
        ))
    db.session.commit()
    db.session.refresh(copy)

    return jsonify({
        'message': 'Section berhasil diduplikasi',
        'section': {
            'id': copy.id, 'title': copy.title, 'position': copy.position,
            'contents': [_serialize_content(c) for c in sorted(copy.contents, key=lambda x: x.position)],
        },
    }), 201


# ============================================================
# FILES
# ============================================================

@jwt_required()
def upload_material_file(material_id):
    user = _get_current_user()
    if not user:
        return jsonify({'error': 'User not found'}), 404

    material = Material.query.get(material_id)
    if not material:
        return jsonify({'error': 'Material not found'}), 404

    if not _can_manage(material, user):
        return jsonify({'error': 'Anda hanya dapat mengubah materi milik sendiri'}), 403

    file = request.files.get('file')
    if not file:
        return jsonify({'error': 'File tidak ditemukan'}), 400

    if not _allowed_file(file.filename):
        return jsonify({'error': 'Tipe file tidak diizinkan (pdf, docx, doc, txt, jpg, jpeg, png, webp, mp4)'}), 400

    saved, err = _save_uploaded_file(file, user.id)
    if err:
        return jsonify({'error': err}), 400

    try:
        new_file = MaterialFile(
            material_id=material.id,
            original_name=file.filename,
            file_name=saved['name'],
            file_size=saved['size'],
            file_type=file.filename.rsplit('.', 1)[-1].lower() if '.' in file.filename else '',
            file_url=saved['url'],
        )
        db.session.add(new_file)
        db.session.commit()
    except Exception as e:
        storage_service.delete_key(saved['key'])
        db.session.rollback()
        traceback.print_exc()
        return jsonify({'error': 'Gagal menyimpan file'}), 500

    return jsonify({
        'message': 'File berhasil diunggah',
        'file': {
            'id': new_file.id,
            'original_name': new_file.original_name,
            'file_name': new_file.file_name,
            'file_size': new_file.file_size,
            'file_type': new_file.file_type,
            'file_url': storage_service.out_url(new_file.file_url),
        },
    }), 201


@jwt_required()
def delete_material_file(material_id, file_id):
    user = _get_current_user()
    if not user:
        return jsonify({'error': 'User not found'}), 404

    material = Material.query.get(material_id)
    if not material:
        return jsonify({'error': 'Material not found'}), 404

    if not _can_manage(material, user):
        return jsonify({'error': 'Anda hanya dapat mengubah materi milik sendiri'}), 403

    material_file = MaterialFile.query.filter_by(id=file_id, material_id=material_id).first()
    if not material_file:
        return jsonify({'error': 'File not found'}), 404

    stored_url = material_file.file_url

    db.session.delete(material_file)
    db.session.commit()

    try:
        storage_service.delete_url(stored_url)
    except Exception as e:
        print('Failed to delete stored object:', e)

    return jsonify({'message': 'File berhasil dihapus'}), 200


# ============================================================
# PROGRESS (siswa)
# ============================================================

@jwt_required()
def record_progress(material_id):
    user = _get_current_user()
    if not user:
        return jsonify({'error': 'User not found'}), 404

    if user.role != 'student':
        return jsonify({'error': 'Hanya siswa yang dapat mencatat progress'}), 403

    material = Material.query.get(material_id)
    if not material:
        return jsonify({'error': 'Material not found'}), 404

    if material.status != 'published':
        return jsonify({'error': 'Materi belum dipublikasikan'}), 403

    data = request.get_json(silent=True) or {}
    section_id = data.get('section_id')
    if not section_id:
        return jsonify({'error': 'section_id wajib diisi'}), 400

    section = MaterialSection.query.filter_by(id=section_id, material_id=material.id).first()
    if not section:
        return jsonify({'error': 'Section tidak ditemukan pada materi ini'}), 404

    existing = MaterialProgress.query.filter_by(
        material_id=material.id, section_id=section.id, student_id=user.id
    ).first()
    if existing:
        return jsonify({'message': 'Progress sudah tercatat', 'recorded': False}), 200

    try:
        db.session.add(MaterialProgress(
            material_id=material.id,
            section_id=section.id,
            student_id=user.id,
        ))
        db.session.commit()
        log_activity(user.id, material.id, 'section_opened', section_id=section.id, silent=True)
        log_activity(user.id, material.id, 'section_completed', section_id=section.id, silent=True)
        return jsonify({'message': 'Progress tercatat', 'recorded': True}), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': f'Gagal mencatat progress: {str(e)}'}), 500


# ============================================================
# STUDENT LEARNING (state, bookmark, note, answer)
# ============================================================

def _student_learning_guard(material_id):
    user = _get_current_user()
    if not user:
        return None, None, jsonify({'error': 'User not found'}), 404
    if user.role != 'student':
        return None, None, jsonify({'error': 'Endpoint ini khusus siswa'}), 403

    material = Material.query.get(material_id)
    if not material:
        return None, None, jsonify({'error': 'Material not found'}), 404
    if material.status != 'published':
        return None, None, jsonify({'error': 'Materi belum dipublikasikan'}), 403
    if not _can_student_access(material, user):
        return None, None, jsonify({'error': 'Materi hanya untuk kelas yang diikuti'}), 403

    return user, material, None, None


def _student_state_payload(material_id, user):
    done_ids = {
        r.section_id for r in MaterialProgress.query.filter_by(
            material_id=material_id, student_id=user.id
        ).all()
    }
    material = Material.query.get(material_id)
    progress = _student_progress_info(material, done_ids)
    state = MaterialStudentState.query.filter_by(
        material_id=material_id, student_id=user.id
    ).first()
    last_section = state.last_section if state and state.last_section_id else None
    return {
        'material_id': material_id,
        'student_progress': progress,
        'completed_section_ids': sorted(done_ids),
        'last_section_id': last_section.id if last_section else None,
        'last_section_title': last_section.title if last_section else None,
        'completed': bool(state.completed if state else False) or progress['finished'],
        'last_accessed': state.last_accessed.isoformat() if state and state.last_accessed else None,
    }


@jwt_required()
def get_material_student_state(material_id):
    user, material, err, code = _student_learning_guard(material_id)
    if err:
        return err, code
    return jsonify(_student_state_payload(material_id, user)), 200


@jwt_required()
def update_material_student_state(material_id):
    user, material, err, code = _student_learning_guard(material_id)
    if err:
        return err, code

    data = request.get_json(silent=True) or {}
    state = MaterialStudentState.query.filter_by(
        material_id=material.id, student_id=user.id
    ).first()
    if not state:
        state = MaterialStudentState(material_id=material.id, student_id=user.id, completed=False)
        db.session.add(state)

    section_id = data.get('section_id')
    if section_id is not None:
        section = MaterialSection.query.filter_by(id=int(section_id), material_id=material.id).first()
        if not section:
            return jsonify({'error': 'Section tidak ditemukan pada materi ini'}), 404
        state.last_section_id = section.id

    state.last_accessed = datetime.utcnow()

    if data.get('completed') is True:
        state.completed = True
        state.completed_at = state.completed_at or datetime.utcnow()

    done_ids = {
        r.section_id for r in MaterialProgress.query.filter_by(
            material_id=material.id, student_id=user.id
        ).all()
    }
    progress = _student_progress_info(material, done_ids)
    if progress['finished']:
        state.completed = True
        state.completed_at = state.completed_at or datetime.utcnow()

    try:
        db.session.commit()
        if state.completed:
            log_activity(user.id, material.id, 'material_completed',
                         section_id=state.last_section_id, silent=True)
            try:
                from src.ml.recommendation import mark_completed
                mark_completed(user.id, material.id)
            except Exception:
                db.session.rollback()
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': f'Gagal menyimpan posisi belajar: {str(e)}'}), 500

    return jsonify({'message': 'Posisi belajar tersimpan', 'state': _student_state_payload(material.id, user)}), 200


_A_OPTIONS = 'ABCDEFGHIJ'


def _norm_text(v):
    """Normalisasi teks untuk penilaian isian singkat (case & spasi-insensitive)."""
    return re.sub(r'\s+', ' ', str(v or '').strip().lower())


def _store_student_answer(user_id, material_id, section_id, content_id,
                          selected_int, answer_json, is_correct, question_index):
    db.session.add(StudentAnswer(
        student_id=user_id,
        material_id=material_id,
        section_id=section_id,
        content_id=content_id,
        selected_answer=selected_int,
        answer_data=json.dumps(answer_json, ensure_ascii=False) if answer_json else None,
        is_correct=bool(is_correct),
        question_index=question_index,
    ))
    db.session.commit()


def _grade_choice_answer(selected_answer, expected):
    """Penilaian pilihan tunggal / benar-salah."""
    try:
        selected = int(selected_answer)
    except (TypeError, ValueError):
        return False, None, None, {'type': 'choice', 'value': str(selected_answer)}
    try:
        expected_int = int(expected) if expected is not None else None
    except (TypeError, ValueError):
        expected_int = None
    is_correct = (expected_int is not None and selected == expected_int)
    display = f'Jawaban yang benar: {_A_OPTIONS[expected_int]}' if expected_int is not None else None
    return is_correct, display, selected, None


def _grade_multi_answer(selected_answer, expected):
    """Penilaian multi-pilih (checkbox) — himpunan jawaban harus sama."""
    raw = selected_answer if isinstance(selected_answer, list) else []
    try:
        selected = [int(x) for x in raw]
    except (TypeError, ValueError):
        selected = []
    try:
        expected_list = [int(x) for x in (expected or [])]
    except (TypeError, ValueError):
        expected_list = []
    is_correct = bool(expected_list) and sorted(selected) == sorted(expected_list)
    display = ('Jawaban yang benar: ' + ', '.join(_A_OPTIONS[i] for i in expected_list)) \
        if expected_list else None
    return is_correct, display, None, {'type': 'multi_select', 'value': selected}


def _grade_short_answer(selected_answer, expected):
    """Penilaian isian singkat — cocok case-insensitive pada daftar jawaban diterima.
    Jika tidak ada kunci jawaban (pertanyaan pemantik), jawaban apa pun yang
    terisi diterima tanpa dinilai benar/salah."""
    text = str(selected_answer or '')
    if isinstance(expected, list) and expected:
        accepted = [_norm_text(x) for x in expected]
        is_correct = _norm_text(text) in accepted
        display = ' / '.join(str(x) for x in expected)
    elif expected:
        is_correct = _norm_text(text) == _norm_text(expected)
        display = str(expected)
    else:
        is_correct = bool(_norm_text(text))
        display = None
    return is_correct, display, None, {'type': 'short_answer', 'value': text}


def _grade_matching_answer(selected_answer, expected, right_items):
    """Penilaian menjodohkan — vektor indeks jawaban kanan per item kiri = kunci."""
    raw = selected_answer if isinstance(selected_answer, list) else []
    try:
        selected = [int(x) for x in raw]
    except (TypeError, ValueError):
        selected = []
    try:
        expected_list = [int(x) for x in (expected or [])]
    except (TypeError, ValueError):
        expected_list = []
    is_correct = bool(expected_list) and len(selected) == len(expected_list) \
        and all(a == b for a, b in zip(selected, expected_list))
    if expected_list and right_items:
        display = ' | '.join(
            f'{_A_OPTIONS[i]}={right_items[expected_list[i]]}' if 0 <= expected_list[i] < len(right_items) else '?'
            for i in range(len(expected_list))
        )
    else:
        display = None
    return is_correct, display, None, {'type': 'matching', 'value': selected}


@jwt_required()
def submit_student_answer(material_id):
    user, material, err, code = _student_learning_guard(material_id)
    if err:
        return err, code

    data = request.get_json(silent=True) or {}
    section_id = data.get('section_id')
    content_id = data.get('content_id')

    if section_id is None or content_id is None:
        return jsonify({'error': 'section_id dan content_id wajib diisi'}), 400

    try:
        section = MaterialSection.query.filter_by(id=int(section_id), material_id=material.id).first()
    except (TypeError, ValueError):
        section = None
    if not section:
        return jsonify({'error': 'Section tidak ditemukan pada materi ini'}), 404

    try:
        content = MaterialContent.query.filter_by(id=int(content_id), section_id=section.id).first()
    except (TypeError, ValueError):
        content = None
    if not content:
        return jsonify({'error': 'Content tidak ditemukan pada section ini'}), 404

    content_data = dict(content.data) if isinstance(content.data, dict) else {}
    explanation = content_data.get('explanation')
    question_index = data.get('question_index')

    # ---------- Diagram interaktif berlabel ----------
    if content.type == 'diagram':
        answers = data.get('answers')
        if not isinstance(answers, dict) or not answers:
            return jsonify({'error': 'answers wajib diisi (pemetaan titik ke label)'}), 400
        points = content_data.get('points') or []
        expected_map = {str(p.get('id')): str(p.get('label') or '').strip()
                        for p in points if isinstance(p, dict) and p.get('id')}
        correct = bool(expected_map) and len(answers) == len(points) and all(
            str(k) in expected_map and _norm_text(v) == _norm_text(expected_map[str(k)])
            for k, v in answers.items()
        )
        try:
            _store_student_answer(user.id, material.id, section.id, content.id,
                                  None, {'type': 'diagram', 'answers': answers}, correct, None)
            mark_content_viewed(user.id, material.id, content.id, silent=True)
            log_activity(user.id, material.id, 'question_answered', section_id=section.id,
                         content_id=content.id,
                         data={'correct': correct, 'block_type': 'diagram'}, silent=True)
        except Exception as e:
            db.session.rollback()
            return jsonify({'error': f'Gagal menyimpan jawaban: {str(e)}'}), 500
        return jsonify({'message': 'Jawaban tersimpan', 'correct': correct,
                        'explanation': explanation or None}), 201

    # ---------- Soal / kuis dengan variasi tipe ----------
    selected_answer = data.get('selected_answer')
    if selected_answer is None:
        return jsonify({'error': 'selected_answer wajib diisi'}), 400

    question_obj = None
    expected = content_data.get('correct_answer')
    qtype = content_data.get('qtype') or 'multiple_choice'
    right_items = content_data.get('right') or []
    if isinstance(content_data.get('questions'), list):
        questions = content_data['questions']
        try:
            qi = int(question_index) if question_index is not None else None
        except (TypeError, ValueError):
            qi = None
        if qi is not None and 0 <= qi < len(questions) and isinstance(questions[qi], dict):
            question_obj = questions[qi]
        else:
            for q in questions:
                if isinstance(q, dict) and q.get('correct_answer') is not None:
                    question_obj = q
                    break
        if question_obj is not None:
            expected = question_obj.get('correct_answer')
            explanation = question_obj.get('explanation')
            qtype = question_obj.get('qtype') or 'multiple_choice'
            right_items = question_obj.get('right') or []

    if qtype == 'short_answer':
        is_correct, display, stored_int, stored_json = _grade_short_answer(selected_answer, expected)
    elif qtype == 'multi_select':
        is_correct, display, stored_int, stored_json = _grade_multi_answer(selected_answer, expected)
    elif qtype == 'matching':
        is_correct, display, stored_int, stored_json = _grade_matching_answer(selected_answer, expected, right_items)
    else:
        is_correct, display, stored_int, stored_json = _grade_choice_answer(selected_answer, expected)

    try:
        _store_student_answer(user.id, material.id, section.id, content.id,
                              stored_int, stored_json, is_correct, question_index)
        mark_content_viewed(user.id, material.id, content.id, silent=True)
        log_activity(user.id, material.id, 'question_answered', section_id=section.id,
                     content_id=content.id,
                     data={'correct': is_correct, 'question_index': question_index, 'qtype': qtype},
                     silent=True)
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': f'Gagal menyimpan jawaban: {str(e)}'}), 500

    payload = {'message': 'Jawaban tersimpan', 'correct': is_correct,
               'explanation': explanation or None}
    if not is_correct and display:
        payload['expected'] = display
    return jsonify(payload), 201


@jwt_required()
def get_material_bookmarks(material_id):
    user, material, err, code = _student_learning_guard(material_id)
    if err:
        return err, code

    bookmarks = MaterialBookmark.query.filter_by(
        material_id=material.id, student_id=user.id
    ).all()
    result = [{
        'id': b.id,
        'section_id': b.section_id,
        'content_id': b.content_id,
        'section_title': b.section.title if b.section else None,
        'created_at': b.created_at.isoformat() if b.created_at else None,
    } for b in bookmarks]
    return jsonify(result), 200


@jwt_required()
def create_material_bookmark(material_id):
    user, material, err, code = _student_learning_guard(material_id)
    if err:
        return err, code

    data = request.get_json(silent=True) or {}
    section_id = data.get('section_id')
    content_id = data.get('content_id')

    if content_id is not None:
        content = MaterialContent.query.get(int(content_id))
        if not content:
            return jsonify({'error': 'Content tidak ditemukan'}), 404
        section_id = content.section_id
    elif section_id is not None:
        section = MaterialSection.query.filter_by(id=int(section_id), material_id=material.id).first()
        if not section:
            return jsonify({'error': 'Section tidak ditemukan pada materi ini'}), 404
    else:
        return jsonify({'error': 'section_id atau content_id wajib diisi'}), 400

    existing = MaterialBookmark.query.filter_by(
        student_id=user.id, material_id=material.id,
        section_id=section_id, content_id=content_id,
    ).first()
    if existing:
        return jsonify({'message': 'Bookmark sudah tersimpan', 'bookmark': {'id': existing.id}}), 200

    bookmark = MaterialBookmark(
        student_id=user.id, material_id=material.id,
        section_id=section_id, content_id=content_id,
    )
    db.session.add(bookmark)
    try:
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': f'Gagal menyimpan bookmark: {str(e)}'}), 500

    return jsonify({'message': 'Bookmark tersimpan', 'bookmark': {
        'id': bookmark.id, 'section_id': bookmark.section_id, 'content_id': bookmark.content_id,
    }}), 201


@jwt_required()
def delete_material_bookmark(material_id, bookmark_id):
    user, material, err, code = _student_learning_guard(material_id)
    if err:
        return err, code

    bookmark = MaterialBookmark.query.filter_by(id=bookmark_id, material_id=material.id, student_id=user.id).first()
    if not bookmark:
        return jsonify({'error': 'Bookmark tidak ditemukan'}), 404

    db.session.delete(bookmark)
    db.session.commit()
    return jsonify({'message': 'Bookmark dihapus'}), 200


@jwt_required()
def get_material_notes(material_id):
    user, material, err, code = _student_learning_guard(material_id)
    if err:
        return err, code

    notes = StudentNote.query.filter_by(
        material_id=material.id, student_id=user.id
    ).order_by(StudentNote.updated_at.desc()).all()
    result = [{
        'id': n.id,
        'section_id': n.section_id,
        'content_id': n.content_id,
        'section_title': n.section.title if n.section else None,
        'note': n.note,
        'created_at': n.created_at.isoformat() if n.created_at else None,
        'updated_at': n.updated_at.isoformat() if n.updated_at else None,
    } for n in notes]
    return jsonify(result), 200


@jwt_required()
def create_material_note(material_id):
    user, material, err, code = _student_learning_guard(material_id)
    if err:
        return err, code

    data = request.get_json(silent=True) or {}
    note_text = (data.get('note') or '').strip()
    if not note_text:
        return jsonify({'error': 'Isi catatan tidak boleh kosong'}), 400

    section_id = data.get('section_id')
    content_id = data.get('content_id')

    if content_id is not None:
        content = MaterialContent.query.get(int(content_id))
        if not content:
            return jsonify({'error': 'Content tidak ditemukan'}), 404
        section_id = content.section_id
    elif section_id is not None:
        section = MaterialSection.query.filter_by(id=int(section_id), material_id=material.id).first()
        if not section:
            return jsonify({'error': 'Section tidak ditemukan pada materi ini'}), 404

    existing = StudentNote.query.filter_by(
        student_id=user.id, material_id=material.id,
        section_id=section_id, content_id=content_id,
    ).first()
    try:
        if existing:
            existing.note = note_text
            existing.updated_at = datetime.utcnow()
            db.session.commit()
            return jsonify({'message': 'Catatan diperbarui', 'note': {'id': existing.id}}), 200

        note = StudentNote(
            student_id=user.id, material_id=material.id,
            section_id=section_id, content_id=content_id, note=note_text,
        )
        db.session.add(note)
        db.session.commit()
        return jsonify({'message': 'Catatan tersimpan', 'note': {'id': note.id}}), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': f'Gagal menyimpan catatan: {str(e)}'}), 500


@jwt_required()
def update_student_note(note_id):
    user = _get_current_user()
    if not user:
        return jsonify({'error': 'User not found'}), 404
    if user.role != 'student':
        return jsonify({'error': 'Endpoint ini khusus siswa'}), 403

    note = StudentNote.query.filter_by(id=note_id, student_id=user.id).first()
    if not note:
        return jsonify({'error': 'Catatan tidak ditemukan'}), 404

    data = request.get_json(silent=True) or {}
    note_text = (data.get('note') or '').strip()
    if not note_text:
        return jsonify({'error': 'Isi catatan tidak boleh kosong'}), 400

    note.note = note_text
    note.updated_at = datetime.utcnow()
    db.session.commit()
    return jsonify({'message': 'Catatan diperbarui'}), 200


@jwt_required()
def delete_student_note(note_id):
    user = _get_current_user()
    if not user:
        return jsonify({'error': 'User not found'}), 404
    if user.role != 'student':
        return jsonify({'error': 'Endpoint ini khusus siswa'}), 403

    note = StudentNote.query.filter_by(id=note_id, student_id=user.id).first()
    if not note:
        return jsonify({'error': 'Catatan tidak ditemukan'}), 404

    db.session.delete(note)
    db.session.commit()
    return jsonify({'message': 'Catatan dihapus'}), 200
