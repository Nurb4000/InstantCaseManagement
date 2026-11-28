"""Q2 regression: the live DB schema (built by Flask-Migrate in create_app)
must stay consistent with the ORM models.

The app builds its schema via alembic migrations, not db.create_all(), so a
model change that isn't mirrored in a migration would silently drift from the
database. This test inspects the migrated schema after ``create_app`` and
asserts it matches the models — columns present/absent, nullable flags, and
model-defined indexes. Catches both missing columns (migration forgot to add
them) and extra columns (migration left stale ones behind).
"""
import sqlalchemy as sa

from app import db


def _migrated_columns(insp, table):
    return {c['name']: c for c in insp.get_columns(table)}


def test_migrations_match_models(app):
    with app.app_context():
        insp = sa.inspect(db.engine)
        tables = set(insp.get_table_names())

        from app.models import (  # noqa: F401  (import for side-effect registration)
            Case, User, Group, OrgSetting, CaseState, CaseType, CaseCategory,
            Attachment, Comment, EmailLog, SLAEvent, OLAEvent, AuditLog,
            LoginAttempt, KnowledgeArticle, Notification, RoutingRule,
            InventoryItem,
        )
        models = [Case, User, Group, OrgSetting, CaseState, CaseType,
                  CaseCategory, Attachment, Comment, EmailLog, SLAEvent,
                  OLAEvent, AuditLog, LoginAttempt, KnowledgeArticle,
                  Notification, RoutingRule, InventoryItem]

        problems = []
        for model in models:
            name = model.__tablename__
            if name not in tables:
                problems.append(f'{name}: table missing from migrated DB')
                continue
            cols_db = _migrated_columns(insp, name)
            model_cols = {c.name: c for c in model.__table__.columns}

            for cn in model_cols:
                if cn not in cols_db:
                    problems.append(f'{name}.{cn}: column missing in DB')
            for cn in cols_db:
                if cn not in model_cols:
                    problems.append(f'{name}.{cn}: stale column in DB (not in model)')
            for cn, cdef in cols_db.items():
                if cn in model_cols:
                    db_null = cdef.get('nullable', True)
                    mdl_null = model_cols[cn].nullable
                    if db_null != mdl_null:
                        problems.append(
                            f'{name}.{cn}: nullable DB={db_null} MODEL={mdl_null}'
                        )

            # model-defined indexes must exist in the migrated schema
            db_indexes = {(tuple(i['column_names']), i['unique'])
                          for i in insp.get_indexes(name)}
            for idx in model.__table__.indexes:
                cols = tuple(c.name for c in idx.columns)
                if not any(set(dcols) == set(cols) and u == idx.unique
                           for dcols, u in db_indexes):
                    problems.append(f'{name}.{idx.name or cols}: index missing in DB')

            # M25: declared foreign keys must survive the migration chain too.
            db_fks = {(tuple(fk['constrained_columns']), fk['referred_table'])
                      for fk in insp.get_foreign_keys(name)}
            for fk in model.__table__.foreign_keys:
                key = ((fk.parent.name,), fk.column.table.name)
                if key not in db_fks:
                    problems.append(f'{name}.{fk.parent.name}: FK to '
                                    f'{fk.column.table.name} missing in DB')

        assert not problems, 'Schema/migration drift:\n' + '\n'.join(problems)


def test_every_migration_has_downgrade():
    """M25: every migration must be reversible, even if we rarely use it."""
    from pathlib import Path

    versions = Path(__file__).resolve().parents[1] / 'migrations' / 'versions'
    paths = list(versions.glob('*.py'))
    assert paths
    for path in paths:
        assert 'def downgrade(' in path.read_text(), path.name


def test_migrations_downgrade_and_upgrade_roundtrip(monkeypatch, tmp_path):
    """M25: downgrading to base and upgrading again must rebuild the schema."""
    from app import create_app, db
    from flask_migrate import downgrade, upgrade

    monkeypatch.setenv('DATABASE_URL', f'sqlite:///{tmp_path}/roundtrip.db')
    monkeypatch.setenv('SECRET_KEY', 'c' * 40)
    monkeypatch.setenv('ADMIN_CREATE', 'false')
    app = create_app(testing=True)
    with app.app_context():
        downgrade(revision='base')
        assert 'case' not in sa.inspect(db.engine).get_table_names()
        upgrade()
        tables = set(sa.inspect(db.engine).get_table_names())
        assert {'case', 'user', 'audit_log', 'notification'} <= tables
