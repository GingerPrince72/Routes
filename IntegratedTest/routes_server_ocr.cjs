const fs = require('node:fs');
const path = require('node:path');
const { createWorker, OEM } = require('tesseract.js');

async function run() {
  const languageDir = path.join(__dirname, 'ocr-language');
  if (require('tesseract.js/package.json').version !== '7.0.0' ||
      !fs.statSync(path.join(languageDir, 'eng.traineddata')).isFile()) {
    throw new Error('Configured OCR dependency is unavailable');
  }
  const image = fs.readFileSync(0);
  if (!image.length || image.length > 10 * 1024 * 1024) throw new Error('Invalid OCR input size');
  const worker = await createWorker('eng', OEM.LSTM_ONLY, {
    langPath: languageDir, cacheMethod: 'none', gzip: false, errorHandler: () => {}
  });
  try {
    const modes = process.argv[2] === 'line' ? ['7'] : ['6', '11'];
    const results = [];
    for (const mode of modes) {
      await worker.setParameters({ tessedit_pageseg_mode: mode });
      const result = await worker.recognize(image, {}, { tsv: true });
      results.push(result.data.tsv || '');
    }
    process.stdout.write(JSON.stringify(results));
  } finally {
    await worker.terminate();
  }
}
run().catch(() => { process.stderr.write('Routes OCR reader failed\n'); process.exitCode = 1; });
