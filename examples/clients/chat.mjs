import OpenAI from 'openai';
import { randomUUID } from 'node:crypto';

try {
  const port = Number(process.env.DOT_PORT ?? 18861);
  const apiKey = process.env.DOT_LOCAL_API_KEY;
  if (!Number.isInteger(port) || port < 1 || port > 65535 || !apiKey) throw Error();
  const client = new OpenAI({ apiKey, baseURL: `http://127.0.0.1:${port}/v1`,
    maxRetries: 0, timeout: 210000, defaultHeaders: { 'X-Dot-Binding': randomUUID() } });
  const reply = await client.chat.completions.create({ model: 'astra-6.2-ultra',
    messages: [{ role: 'user', content: 'Reply exactly READY' }]
  }, { headers: { 'Idempotency-Key': randomUUID() } });
  console.log(reply.choices[0].message.content);
} catch {
  console.error('Check local request status before retrying.');
  process.exitCode = 1;
}
