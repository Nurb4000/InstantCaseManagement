"""N1: simplified inventory catalogue and case-item association."""
from app import db
from app.models import Case, Group, InventoryItem, User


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
