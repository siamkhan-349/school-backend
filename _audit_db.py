import os, django, json
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from django.db import connection
from django.apps import apps

q = connection.cursor()
tables = connection.introspection.table_names(q)
tables.sort()
print("TOTAL TABLES:", len(tables))
print()
print(f"{'TABLE':58} {'ROWS':>8}")
print("-" * 70)
empty = []
counts = {}
for t in tables:
    try:
        q.execute(f'SELECT COUNT(*) FROM "{t}"')
        n = q.fetchone()[0]
    except Exception as e:
        n = -1
        connection.rollback()
    counts[t] = n
    print(f"{t:58} {n:>8}")
    if n == 0:
        empty.append(t)

print()
print("=== EMPTY TABLES ({}) ===".format(len(empty)))
for t in empty:
    print(" -", t)

print()
print("=== MODEL -> TABLE MAP ===")
for model in apps.get_models():
    if model._meta.managed and model._meta.db_table in counts:
        print(f"{model._meta.label:45} {model._meta.db_table:45} rows={counts[model._meta.db_table]}")
