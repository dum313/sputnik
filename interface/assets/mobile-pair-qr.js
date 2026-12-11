/* QR строится в открытом кабинете. Строка подключения нужна только до привязки. */
window.SputnikPairQR = function (pairingUri) {
  const symbol = qrcodegen.QrCode.encodeText(pairingUri, qrcodegen.QrCode.Ecc.MEDIUM);
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  const quietZone = 4;
  const side = symbol.size + quietZone * 2;
  svg.setAttribute("viewBox", `0 0 ${side} ${side}`);
  svg.setAttribute("width", "232");
  svg.setAttribute("height", "232");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", "QR-код для подключения Android к этому Mac");
  svg.setAttribute("shape-rendering", "crispEdges");
  const paper = document.createElementNS(ns, "rect");
  paper.setAttribute("width", String(side));
  paper.setAttribute("height", String(side));
  paper.setAttribute("fill", "#fff");
  const pixels = [];
  for (let y = 0; y < symbol.size; y++) {
    for (let x = 0; x < symbol.size; x++) {
      if (symbol.getModule(x, y)) pixels.push(`M${x + quietZone},${y + quietZone}h1v1h-1z`);
    }
  }
  const ink = document.createElementNS(ns, "path");
  ink.setAttribute("d", pixels.join(""));
  ink.setAttribute("fill", "#000");
  svg.append(paper, ink);
  return svg;
};
