// Call the adapter through Google's Node.js client.
// npm install @googleapis/customsearch
import { customsearch } from '@googleapis/customsearch';

const cs = customsearch({
  version: 'v1',
  auth: 'choose-a-long-random-string', // sent as the key parameter
  rootUrl: 'http://127.0.0.1:8000/',  // new
});
const res = await cs.cse.list({ cx: 'dev-docs', q: 'fetch abort timeout', num: 5 });
for (const item of res.data.items ?? []) console.log(item.displayLink, item.link);
