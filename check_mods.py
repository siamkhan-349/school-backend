import sqlite3
conn = sqlite3.connect(r'D:/Projects_Siam/Full_Stack/School-Management-Software/school_backend/db.sqlite3')
cur = conn.cursor()
cur.execute('SELECT key,name,category,is_mandatory FROM core_module ORDER BY id')
for r in cur.fetchall():
    print(r)
print('===')
cur.execute('SELECT enabled_modules FROM core_subscription')
for r in cur.fetchall():
    print(r)
conn.close()
