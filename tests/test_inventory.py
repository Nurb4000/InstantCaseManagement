"""N1: simplified inventory catalogue and case-item association."""
import csv
import io

from app import db
from app.models import (Case, CaseCategory, Group, InventoryItem, User)


def _seed(app):
    with app.app_context():
        group = Group(name='Field Operations')
        user = User(username='inventory-user', email='inventory@example.com')
        user.set_password('Str0ng!Passw0rd')
        db.session.add_all([group, user])
        db.session.flush()
        item = InventoryItem(name='Field laptop 01', group_id=group.id,
                             location='Depot A')
        db.session.add(item)
        db.session.flush()
        case = Case(title='Broken laptop', description='Will not boot',
                    user_id=user.id, inventory_item_id=item.id)
        db.session.add(case)
        db.session.commit()
        return group.id, item.id, case.id


def test_inventory_item_is_owned_by_group_and_linked_from_case(app):
    group_id, item_id, case_id = _seed(app)
    with app.app_context():
        item = InventoryItem.query.get(item_id)
        case = Case.query.get(case_id)
        assert item.group_id == group_id
        assert item in Group.query.get(group_id).inventory_items
        assert case.inventory_item_id == item_id
        assert case.inventory_item is item


def _make_item(app, name, group_name, location=None):
    with app.app_context():
        group = Group.query.filter_by(name=group_name).first()
        if group is None:
            group = Group(name=group_name)
            db.session.add(group)
            db.session.flush()
        item = InventoryItem(name=name, group_id=group.id,
                             location=location)
        db.session.add(item)
        db.session.commit()
        return item.id, group.id


def _category_name(app):
    with app.app_context():
        category = CaseCategory.query.filter_by(hidden=False).first()
        if category is None:
            category = CaseCategory(name='Software', sort_order=0)
            db.session.add(category)
            db.session.commit()
        return category.name


def test_admin_can_create_and_filter_inventory_items(staff_client, app):
    with app.app_context():
        group_id = Group.query.filter_by(name='Triage').one().id
    response = staff_client.post('/admin/inventory/create', data={
        'name': 'Portable scanner 01', 'group_id': str(group_id),
        'location': 'Depot A', 'notes': 'Barcode reader',
    }, follow_redirects=True)
    assert response.status_code == 200
    with app.app_context():
        item = InventoryItem.query.filter_by(name='Portable scanner 01').one()
        assert item.group_id == group_id
        assert item.location == 'Depot A'
    body = staff_client.get(
        f'/admin/inventory?group_id={group_id}').get_data(as_text=True)
    assert 'Portable scanner 01' in body
    empty = staff_client.get(
        '/admin/inventory?group_id=999999').get_data(as_text=True)
    assert 'No inventory items yet' in empty


def test_case_submit_edit_and_detail_show_workgroup_owned_item(staff_client, app):
    item_id, _ = _make_item(app, 'Docking station 07', 'Triage')
    category = _category_name(app)
    response = staff_client.post('/submit_case', data={
        'title': 'Dock failure', 'description': 'Will not charge',
        'case_type': 'Technical', 'category': category,
        'inventory_item_id': str(item_id),
    }, follow_redirects=True)
    assert response.status_code == 200
    with app.app_context():
        case = Case.query.filter_by(title='Dock failure').one()
        assert case.inventory_item_id == item_id
    detail = staff_client.get(f'/case/{case.id}').get_data(as_text=True)
    assert 'Docking station 07' in detail
    assert 'Triage workgroup' in detail

    response = staff_client.post(f'/case/{case.id}/edit', data={
        'title': 'Dock failure', 'description': 'Will not charge',
        'case_type': 'Technical', 'category': category,
        'state_id': str(case.state_id or ''), 'inventory_item_id': '0',
        'state_change_reason': 'inventory correction',
    }, follow_redirects=True)
    assert response.status_code == 200
    with app.app_context():
        assert Case.query.get(case.id).inventory_item_id is None


def test_deleting_item_clears_case_links(staff_client, app):
    item_id, _ = _make_item(app, 'Test monitor', 'Triage')
    category = _category_name(app)
    staff_client.post('/submit_case', data={
        'title': 'Display issue', 'description': 'Flickers',
        'case_type': 'Technical', 'category': category,
        'inventory_item_id': str(item_id),
    }, follow_redirects=True)
    with app.app_context():
        case = Case.query.filter_by(title='Display issue').one()
    staff_client.post(f'/admin/inventory/{item_id}/delete',
                      follow_redirects=True)
    with app.app_context():
        assert InventoryItem.query.get(item_id) is None
        assert Case.query.get(case.id).inventory_item_id is None


def test_group_deletion_reassigns_inventory_items(staff_client, app):
    item_id, old_group_id = _make_item(app, 'Relay unit', 'Retired team')
    with app.app_context():
        new_group_id = Group.query.filter_by(name='Triage').one().id
    response = staff_client.post(
        f'/admin/groups/{old_group_id}/delete',
        data={'reassign_group_id': str(new_group_id)},
        follow_redirects=True)
    assert response.status_code == 200
    with app.app_context():
        assert Group.query.get(old_group_id) is None
        assert InventoryItem.query.get(item_id).group_id == new_group_id


def _upload_csv(client, header, rows):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(header)
    for row in rows:
        writer.writerow(row)
    return client.post('/admin/cases/import', data={
        'file': (io.BytesIO(out.getvalue().encode('utf-8')), 'cases.csv'),
    }, content_type='multipart/form-data', follow_redirects=True)


def test_inventory_item_round_trips_through_csv(staff_client, app):
    from app.routes.cases import CASE_CSV_HEADER

    item_id, _ = _make_item(app, 'CSV switch', 'Triage')
    with app.app_context():
        case = Case(title='Inventory CSV case', description='Port issue',
                    user_id=User.query.filter_by(username='staffadmin').one().id,
                    case_type='Technical', category='Software',
                    inventory_item_id=item_id)
        db.session.add(case)
        db.session.commit()
        cid = case.id

    body = staff_client.get('/export/all').get_data(as_text=True).lstrip('\ufeff')
    exported = next(row for row in csv.DictReader(io.StringIO(body))
                    if row['Title'] == 'Inventory CSV case')
    assert exported['Inventory Item'] == 'CSV switch'

    with app.app_context():
        db.session.delete(Case.query.get(cid))
        db.session.commit()

    response = _upload_csv(
        staff_client, CASE_CSV_HEADER,
        [[exported[name] for name in CASE_CSV_HEADER]])
    assert response.status_code == 200
    with app.app_context():
        imported = Case.query.filter_by(title='Inventory CSV case').one()
        assert imported.inventory_item_id == item_id


def test_import_skips_unknown_inventory_item(staff_client, app):
    from app.routes.cases import CASE_CSV_HEADER

    with app.app_context():
        username = User.query.filter_by(username='staffadmin').one().username
    row = {name: '' for name in CASE_CSV_HEADER}
    row.update({'Title': 'Unknown inventory case',
                'Description': 'Skip me', 'Submitted By': username,
                'Inventory Item': 'Not in catalogue'})
    response = _upload_csv(
        staff_client, CASE_CSV_HEADER,
        [[row[name] for name in CASE_CSV_HEADER]])
    assert 'inventory item' in response.get_data(as_text=True).lower()
    with app.app_context():
        assert Case.query.filter_by(title='Unknown inventory case').first() is None
