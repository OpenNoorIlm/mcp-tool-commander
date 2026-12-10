const { Document, Packer, Paragraph, ImageRun, PageOrientation } = require('docx');
const fs = require('fs');
const path = require('path');

// A4 in EMU: 1 inch = 914400 EMU, A4 = 210mm x 297mm
// In DXA: 1440 per inch, A4 = 11906 x 16838 DXA
const A4_W_DXA = 11906;
const A4_H_DXA = 16838;
// Image display size: A4 minus margins (0 margins for full bleed)
// EMU: A4 210mm = 7480314 EMU, 297mm = 10584044 EMU
const IMG_W_EMU = 7480314;
const IMG_H_EMU = 10584044;

async function main() {
  const imgListFile = process.argv[2];
  const outputDocx = process.argv[3];

  const imgPaths = fs.readFileSync(imgListFile, 'utf8').trim().split('\n').filter(Boolean);

  const children = [];
  for (const imgPath of imgPaths) {
    const data = fs.readFileSync(imgPath);
    children.push(
      new Paragraph({
        spacing: { before: 0, after: 0 },
        children: [
          new ImageRun({
            data,
            type: "png",
            transformation: { width: IMG_W_EMU / 9144, height: IMG_H_EMU / 9144 },
          }),
        ],
      })
    );
  }

  const doc = new Document({
    sections: [{
      properties: {
        page: {
          size: { width: A4_W_DXA, height: A4_H_DXA },
          margin: { top: 0, bottom: 0, left: 0, right: 0 },
        },
      },
      children,
    }],
  });

  const buf = await Packer.toBuffer(doc);
  fs.writeFileSync(outputDocx, buf);
  console.log('Done: ' + outputDocx);
}

main().catch(e => { console.error(e); process.exit(1); });
