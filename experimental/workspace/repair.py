"""Bounded correction of opt-in text answers. Never reissue an uncertain turn."""
import re,hashlib

def init(db):
    db.execute('CREATE TABLE IF NOT EXISTS correction(root TEXT PRIMARY KEY, brief TEXT NOT NULL, budget INTEGER NOT NULL, status TEXT NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS revision(id TEXT PRIMARY KEY, root TEXT NOT NULL, attempt INTEGER NOT NULL, UNIQUE(root,attempt))')

def submit(db,t,prompt,brief,expected,budget=2):
    if not re.fullmatch('[a-z0-9-]{5,38}',t) or type(budget)!=int or not 1<=budget<=2:raise ValueError('scope')
    if not all(type(v)==str and v.strip() and len(v)<=3000 for v in (prompt,brief,expected)):raise ValueError('size')
    with db:
        db.execute('INSERT INTO jobs VALUES(?,?,?,NULL)',(t,prompt,'ready'))
        db.execute('INSERT INTO expected VALUES(?,?)',(t,expected.strip()))
        db.execute('INSERT INTO correction VALUES(?,?,?,?)',(t,brief,budget,'active'))
        db.execute('INSERT INTO revision VALUES(?,?,0)',(t,t))

def advance(db):
    with db:
        db.execute('BEGIN IMMEDIATE')
        rows=db.execute('''SELECT r.root,r.id,r.attempt,c.budget,c.brief,j.state,j.answer,e.value
        FROM correction c JOIN revision r USING(root) JOIN jobs j ON j.id=r.id JOIN expected e ON e.id=c.root
        WHERE c.status='active' AND r.attempt=(SELECT max(attempt) FROM revision WHERE root=c.root)''').fetchall()
        for root,t,i,limit,brief,state,ans,expected in rows:
            if state not in ('accepted','review') or not ans:continue
            if ans.strip()==expected or i>=limit:
                db.execute('UPDATE correction SET status=? WHERE root=?',('accepted' if ans.strip()==expected else 'exhausted',root));continue
            rid='fix-'+hashlib.sha256(root.encode()).hexdigest()[:28]+'-'+str(i+1)
            hint='Output only decimal digits.' if expected.isdecimal() else 'Check spelling, order, casing and format.'
            q=f'Correction {i+1}. Exact check rejected the previous answer. {hint} Recompute independently. Owner requirement: {brief}'
            db.execute('INSERT INTO jobs VALUES(?,?,?,NULL)',(rid,q,'ready'))
            db.execute('INSERT INTO expected VALUES(?,?)',(rid,expected))
            db.execute('INSERT INTO revision VALUES(?,?,?)',(rid,root,i+1))
            db.execute("UPDATE jobs SET state='rejected' WHERE id=?",(t,))
