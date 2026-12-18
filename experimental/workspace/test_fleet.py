import sys,sqlite3,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
import fleet
class Test(unittest.TestCase):
 def test_route(self):
  self.assertIsNone(fleet.plan('case1','a',{1:0},True))
  self.assertEqual(fleet.plan('case2','a',{1:2,3:1,9:5},False),3)
  self.assertIsNone(fleet.plan('case3','a',{13:0},False))
 def test_recover(self):
  db=sqlite3.connect(':memory:');fleet.init(db);calls=[]
  db.executemany("insert into jobs values(?,?,'ready',NULL)",[(f'test{i}','query') for i in range(5)]);db.commit()
  def transport(n,t,q):
   calls.append((n,t,q));return None if n==3 and q else 'done'
  fleet.tick(db,transport,lambda n:n!=4)
  self.assertEqual({n for n,t,q in calls},{1,3,9})
  fleet.tick(db,transport,lambda n:True)
  self.assertEqual(len([1 for n,t,q in calls if q]),5)
  self.assertEqual(len({t for n,t,q in calls if q}),5)
  self.assertEqual(db.execute('select sum(recovered) from fleet').fetchone()[0],1)
  self.assertIn(4,[n for n,t,q in calls])
 def test_unconfirmed(self):
  db=sqlite3.connect(':memory:');fleet.init(db);calls=[]
  db.execute("insert into jobs values('lost1','test','ready',NULL)");db.commit()
  for i in range(2):fleet.tick(db,lambda n,t,q:calls.append(q),lambda n:True)
  self.assertEqual(calls,['test',None]);self.assertEqual(db.execute('select state from jobs').fetchone()[0],'unknown')
if __name__=='__main__':unittest.main()
