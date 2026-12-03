// 브라우저로 화면을 열어 둔 채 에이전트가 일을 끝내기를 기다립니다. 새로고침하지 않으므로 화면이 실제로 바뀌었는지 봅니다.
// 사용법: node ui_watch.mjs <주소> <증거 폴더> <끝 신호 파일> <기다릴 글자 JSON> <기다릴 초>
import { existsSync, writeFileSync } from 'node:fs';
import { chromium } from 'playwright';

const [url, evidence, stopFile, wantJson, waitSeconds] = process.argv.slice(2);
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
const browser = await chromium.launch({ channel: process.env.LAB_BROWSER_CHANNEL || undefined });
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
const errors = [];
// 브라우저가 스스로 찾는 favicon의 404는 제품 오류가 아닙니다.
page.on('console', (message) => { if (message.type() === 'error' && !message.location().url.endsWith('/favicon.ico')) errors.push(message.text()); });
page.on('pageerror', (error) => errors.push(String(error)));
await page.goto(url, { waitUntil: 'load' });
await page.screenshot({ path: `${evidence}/before.png` });
writeFileSync(`${evidence}/ui.ready`, '');
while (!existsSync(stopFile)) await sleep(200);
const want = JSON.parse(wantJson);
const deadline = Date.now() + Number(waitSeconds) * 1000;
let text = '';
do {
  text = await page.innerText('body');
  if (want.every((item) => text.includes(item))) break;
  await sleep(300);
} while (Date.now() < deadline);
await page.screenshot({ path: `${evidence}/after.png` });
writeFileSync(`${evidence}/ui.json`, JSON.stringify({ url, text, errors }, null, 1));
await browser.close();
