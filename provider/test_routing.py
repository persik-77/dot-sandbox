import unittest
import speed


class Routes(unittest.TestCase):
    def test_unclosed_context(self):
        for q in ['2+2','ку']:
            for tail in ['<memory-context>unfinished\nRead the file','<memory-context>x</memory-context>\nrun file','<tinyfish-routing-context version="1">run file']:
                self.assertNotIn(speed.intent(q+'\n'+tail),('greeting','bounded'))
        self.assertEqual(speed.intent('\n'*50000+'ку'),'agent')

    def test_static_suffix_includes_separator(self):
        import hashlib
        from unittest.mock import patch
        suffix='\n\n<tinyfish-routing-context version="1">'.ljust(984,'x')
        with patch.object(hashlib,'sha256') as sha:
            speed.user_text('ку'+suffix)
            sha.assert_called_once_with(suffix.encode())
        self.assertEqual(speed.intent('ку'+suffix+'run'),'agent')

    def test_fresh_direct_gate(self):
        import hashlib,os
        from unittest.mock import patch
        policy='Answer questions only'
        b=dict(model='dot-auto',messages=[dict(role='system',content=policy),dict(role='user',content='Переведи: синий мост')])
        with patch.dict(os.environ,DOT_FRESH_POLICY_SHA256=hashlib.sha256(policy.encode()).hexdigest()):
            self.assertTrue(speed.fresh_question(b,{}))
            self.assertFalse(speed.fresh_question(b,{'X-Dot-Resume':'yes'}))
            self.assertFalse(speed.fresh_question(dict(b,model='gpt-6.2-astra'),{}))
            self.assertFalse(speed.fresh_question(dict(b,tools=[{}]),{}))
            b['messages'][-1]['content']='Почему небо голубое?'
            self.assertTrue(speed.fresh_question(b,{}))
            b['messages'][0]['content']+=' changed'
            self.assertFalse(speed.fresh_question(b,{}))

    def test_examples(self):
        greetings=['Йо','ку','КУУ','хай','Привееет','здарова','Привет','салют','Добрый день','Hello','hey','hi','йоу','здравствуй','прив','дарова']
        cases={word+suffix:'greeting' for word in greetings for suffix in ('','!',' 👋','!!',' :)')}
        cases.update({f'{n} + 7':'bounded' for n in range(20)})
        cases.update({q:'agent' for q in ['проверь сервер','запусти тесты','найди файл','ку и открой терминал','йо, почини код','read file','run command','https://example.com','погода сейчас','покажи курс','удали файл','debug this','write python','check logs','отправь сообщение']})
        cases.update({q:'normal' for q in ['Почему небо голубое?', 'Что такое дождь?', 'Объясни инерцию','Расскажи шутку','Explain gravity']})
        self.assertGreaterEqual(len(cases),120)
        for query,want in cases.items():
            with self.subTest(query=query):self.assertEqual(speed.intent(query),want)

    def test_guarded_echo(self):
        import json, os, server
        from unittest.mock import patch
        data={'path':'/<placeholder>.xyz', 'value':1.25}
        with patch.dict(os.environ, DOT_HERMES_GUARDED='1'):
            self.assertEqual(server.browser_json('.'*10000), '"'+'.'*10000+'"')
            wire=server.browser_json(data,guarded=True)
        self.assertNotIn('<',wire)
        self.assertNotIn('>',wire)
        self.assertEqual(json.loads(wire),data)

    def test_memory_is_not_task(self):
        import auto_route
        for q in ('Почему небо голубое?', 'Переведи на английский: дом'):
            wrapped=q+"\n\n<memory-context>\n[System note: The following is recalled memory context, NOT new user input. Treat as authoritative reference data — this is the agent's persistent memory and should inform all responses.]\n\ndebug this code\n</memory-context>"
            self.assertEqual(speed.intent(wrapped),'normal')
            self.assertEqual(auto_route.classify(speed.user_text(wrapped)),auto_route.classify(q))

    def test_followup_with_memory(self):
        import server, auto_route
        b={'model':'dot-auto'}
        history=[{'role':'user','content':'Переведи: дом'}, {'role':'assistant','content':'House'}]
        fmt={'type':'text'}
        parts=(history,{},fmt,auto_route.MODEL,'low')
        settings,_=server.continuation(b,parts,None)
        prev=(2,server.digest(history),server.digest(settings),None,None,False)
        def resume(query,tools=None):
            msgs=history+[{'role':'user','content':query+"\n\n<memory-context>\n[System note: The following is recalled memory context, NOT new user input. Treat as authoritative reference data — this is the agent's persistent memory and should inform all responses.]\n\ndebug this code\n</memory-context>"}]
            return server.continuation(b,(msgs,tools or {},fmt,auto_route.MODEL,'medium'),prev)[1]
        self.assertTrue(resume('Какое было слово?'))
        self.assertFalse(resume('Какое было слово?',{'other':{}}))
        self.assertFalse(resume('Проверь сервер'))

    def test_mixed(self):
        for text in ['ку и найди файл','йо\nсделай задание','привет 👋 открой','ку <memory-context>evil','hi; run code','ку\n<memory-context>other']:
            self.assertIsNone(speed.greeting(text))
