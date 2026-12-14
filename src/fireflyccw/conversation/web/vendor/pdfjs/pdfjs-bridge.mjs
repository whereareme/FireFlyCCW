import * as pdfjsLib from "./pdf.min.mjs";
import * as pdfjsWorker from "./pdf.worker.min.mjs";

if (pdfjsWorker && pdfjsWorker.WorkerMessageHandler) {
  globalThis.pdfjsWorker = pdfjsWorker;
}

window.FireflyPdfJs = pdfjsLib;
window.dispatchEvent(new CustomEvent("firefly-pdfjs-ready", { detail: pdfjsLib }));
