import * as pdfjsLib from "./pdf.min.mjs";

const workerUrl = new URL("./pdf.worker.min.mjs", import.meta.url);
pdfjsLib.GlobalWorkerOptions.workerSrc = workerUrl.href;

// file: pages need a direct module URL. Passing an explicit PDFWorker also
// avoids creating a blob wrapper, which the reader's content policy blocks.
let shared = null;
function acquireWorker() {
  if (!shared) {
    let port;
    try {
      port = new Worker(workerUrl, {type: "module"});
      const worker = new pdfjsLib.PDFWorker({port, verbosity: 0});
      shared = {port, worker, users: 0};
    } catch {
      port?.terminate();
      return null;
    }
  }
  const entry = shared;
  entry.users++;
  return {
    worker: entry.worker,
    release() {
      if (--entry.users) return;
      entry.worker.destroy();
      entry.port.terminate();
      shared = null;
    },
  };
}

window.FireflyPdfJs = {...pdfjsLib, acquireWorker};
window.dispatchEvent(new CustomEvent("firefly-pdfjs-ready", { detail: pdfjsLib }));
