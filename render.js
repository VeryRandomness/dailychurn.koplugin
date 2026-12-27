// node render.js in.html out.pdf (run through churn-browser/run.sh)
const { chromium } = require('playwright');
const { pathToFileURL } = require('url');
(async () => {
  const b = await chromium.launch();
  // feed text is untrusted: no scripts
  const p = await b.newPage({ javaScriptEnabled: false });
  await p.goto(pathToFileURL(process.argv[2]).href);
  await p.pdf({ path: process.argv[3], preferCSSPageSize: true, printBackground: true });
  await b.close();
})();
