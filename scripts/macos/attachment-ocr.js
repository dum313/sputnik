// macOS reads the supplied local file. OCR and previews use system frameworks.
ObjC.import("Foundation");
ObjC.import("AppKit");
ObjC.import("PDFKit");
ObjC.import("Vision");
ObjC.import("ImageIO");

function loadImage(url) {
  const src = $.CGImageSourceCreateWithURL(url, null);
  if (!src) throw Error("image");
  const options = $.NSMutableDictionary.alloc.init;
  options.setObjectForKey($(true), $.kCGImageSourceCreateThumbnailFromImageAlways);
  options.setObjectForKey($(true), $.kCGImageSourceCreateThumbnailWithTransform);
  options.setObjectForKey($(2300), $.kCGImageSourceThumbnailMaxPixelSize);
  const image = $.CGImageSourceCreateThumbnailAtIndex(src, 0, options);
  if (!image) throw Error("image");
  return image;
}

function pdfImage(page) {
  const thumb = page.thumbnailOfSizeForBox($.NSMakeSize(1900, 2300), $.kPDFDisplayBoxCropBox);
  const rep = $.NSBitmapImageRep.imageRepWithData(thumb.TIFFRepresentation);
  return rep.CGImage;
}

function recognize(image) {
  const request = $.VNRecognizeTextRequest.alloc.init;
  request.recognitionLevel = $.VNRequestTextRecognitionLevelAccurate;
  const supported = ObjC.deepUnwrap(request.supportedRecognitionLanguagesAndReturnError(null));
  const preferred = ["ru-RU", "en-US"].filter(code => supported.includes(code));
  if (preferred.length) request.recognitionLanguages = $(preferred);
  request.usesLanguageCorrection = true;
  const handler = $.VNImageRequestHandler.alloc.initWithCGImageOptions(image, $({}));
  if (!handler.performRequestsError($([request]), null)) throw Error("recognition");
  const lines = [];
  for (let i = 0; i < request.results.count; i++) {
    const top = request.results.objectAtIndex(i).topCandidates(1);
    if (top.count) lines.push(ObjC.unwrap(top.firstObject.string));
  }
  return lines.join("\n");
}

function run(args) {
  const [input, mime, operation, number, output] = args;
  const url = $.NSURL.fileURLWithPath(input);
  const pdf = mime === "application/pdf" ? $.PDFDocument.alloc.initWithURL(url) : null;
  if (mime === "application/pdf" && (!pdf || pdf.isNil() || pdf.isLocked)) throw Error("pdf");
  const count = pdf ? Number(pdf.pageCount) : 1;
  if (!count) throw Error("empty");
  if (operation === "preview") {
    const index = Number(number) - 1;
    if (index < 0 || index >= count) throw Error("page");
    const image = pdf ? pdfImage(pdf.pageAtIndex(index)) : loadImage(url);
    const rep = $.NSBitmapImageRep.alloc.initWithCGImage(image);
    const data = rep.representationUsingTypeProperties($.NSBitmapImageFileTypeJPEG, $({NSImageCompressionFactor: 0.85}));
    if (!data.writeToFileAtomically(output, true)) throw Error("write");
    return "ok";
  }
  const pages = [];
  const start = Number(number || 1);
  for (let i = start - 1; i < Math.min(count, start + 2); i++) {
    const page = pdf ? pdf.pageAtIndex(i) : null;
    const embedded = page ? ObjC.unwrap(page.string) || "" : "";
    let scanned = "";
    try { scanned = recognize(page ? pdfImage(page) : loadImage(url)); }
    catch (error) {
      if (!embedded.trim()) throw error;
    }
    const merged = [embedded.trim(), scanned.trim()].filter(Boolean);
    pages.push([...new Set(merged)].join("\n").slice(0, 100000));
  }
  return JSON.stringify({count, pages});
}
