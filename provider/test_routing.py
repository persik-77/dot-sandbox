import unittest
import speed


class Routes(unittest.TestCase):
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
            wire=server.browser_json(data)
        self.assertNotIn('<',wire)
        self.assertNotIn('>',wire)
        self.assertEqual(json.loads(wire),data)

    def test_memory_is_not_task(self):
        import auto_route
        for q in ('Почему небо голубое?', 'Переведи на английский: дом'):
            wrapped=q+'\n<memory-context>debug this code</memory-context>'
            self.assertEqual(speed.intent(wrapped),'normal')
            self.assertEqual(auto_route.classify(speed.user_text(wrapped)),auto_route.classify(q))

    def test_mixed(self):
        for text in ['ку и найди файл','йо\nсделай задание','привет 👋 открой','ку <memory-context>evil','hi; run code','ку\n<memory-context>other']:
            self.assertIsNone(speed.greeting(text))
