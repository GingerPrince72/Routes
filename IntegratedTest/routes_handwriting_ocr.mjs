import fs from 'node:fs';
import { pipeline, env, RawImage } from '@huggingface/transformers';

async function run() {
  const localModelPath = process.argv[2];
  if (!localModelPath || !fs.existsSync(localModelPath)) throw new Error('Model unavailable');
  const data = fs.readFileSync(0);
  if (!data.length || data.length > 10 * 1024 * 1024) throw new Error('Invalid input size');
  const crops = JSON.parse(data);
  if (!Array.isArray(crops) || crops.length < 1 || crops.length > 18) throw new Error('Invalid line count');
  env.allowLocalModels = true;
  env.allowRemoteModels = false;
  env.localModelPath = localModelPath;
  env.useFSCache = false;
  const reader = await pipeline('image-to-text', 'Xenova/trocr-small-handwritten', { dtype: 'q8', device: 'cpu' });
  try {
    const results = [];
    for (const crop of crops) {
      const buf = Buffer.from(crop, 'base64');
      const source = await RawImage.fromBlob(new Blob([buf], { type: 'image/png' }));
      const out = await reader(source, { max_new_tokens: 32, num_beams: 2 });
      results.push(String(out?.[0]?.generated_text ?? '').trim());
    }
    process.stdout.write(JSON.stringify(results));
  } finally { await reader.dispose(); }
}
run().catch(() => { process.stderr.write('Local handwriting reader unavailable\n'); process.exitCode = 1; });
