"""Offline transport invariants only. No claims about model understanding."""
import test_context073 as harness

class Turns(harness.unittest.IsolatedAsyncioTestCase):
    asyncSetUp = harness.Boundary.asyncSetUp
    request = harness.Boundary.request
    async def turn_checked(self, messages, conversation='demo', client='a'):
        h={'X-Dot-Client':'hermes-'+client*24,'X-Dot-Binding':'dot-auto','X-Dot-Conversation':conversation}
        status, result=await self.request(dict(model=harness.BASE,reasoning_effort='high',messages=messages),headers=h)
        self.assertEqual(status,200)
        return result['choices'][0]['message'],result['dot']['resumed']

    async def test_revision(self):
        messages=[harness.user('Keep database unchanged. '+('context '*3000))]
        for instruction in ['Implement A and B','Cancel B; add C','Restore B only on Linux']:
            reply,_=await self.turn_checked(messages)
            messages.extend([reply,harness.user(instruction)])
            updated,resume=await self.turn_checked(messages)
            self.assertTrue(resume)
            self.assertIn(instruction,self.sent[-1][0])
            self.assertNotIn('context '*100,self.sent[-1][0])
            messages.append(updated)
            messages.append(harness.user('Report active scope'))

    async def test_rewrite(self):
        reply,_=await self.turn_checked([harness.user('discarded-marker')])
        _,resume=await self.turn_checked([harness.user('compressed-marker'),reply,harness.user('continue')])
        self.assertFalse(resume)
        self.assertNotIn('discarded-marker',self.sent[-1][0])
        self.assertIn('compressed-marker',self.sent[-1][0])

    async def test_cross_session(self):
        history=[harness.user('shared input')]
        reply,_=await self.turn_checked(history)
        for conversation,client in [('other','a'),('demo','b')]:
            _,resume=await self.turn_checked(history+[reply,harness.user('continue')],conversation,client)
            self.assertFalse(resume)
