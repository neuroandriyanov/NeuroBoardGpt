const fs = require("node:fs");
const openCascade = require("occt-import-js");

const MAX_TRIANGLES = 24000;
const DEFAULT_COLOR = [71, 150, 168];

function toRgb(color) {
  return color?.map(channel => Math.round(255 * Math.max(0, Math.min(1, channel)))) ?? DEFAULT_COLOR;
}

function buildTriangles(meshes) {
  const triangles = [];
  for (const mesh of meshes) {
    const points = mesh.attributes.position.array;
    const indices = mesh.index.array;
    const count = indices.length / 3;
    if (triangles.length + count > MAX_TRIANGLES) {
      throw Error("STEP содержит слишком много граней для предпросмотра. Приложите упрощённую сетку STL или OBJ.");
    }
    const surfaces = mesh.brep_faces ?? [];
    const defaultColor = toRgb(mesh.color);
    let surfaceIndex = 0;
    for (let i = 0; i < count; i++) {
      while (surfaceIndex < surfaces.length && surfaces[surfaceIndex].last < i) {
        surfaceIndex++;
      }
      const surface = surfaces[surfaceIndex];
      const rgb = surface?.first <= i && surface.color ? toRgb(surface.color) : defaultColor;
      const triangle = indices.slice(3 * i, 3 * i + 3).map(index => index * 3);
      const vertices = Array.from(triangle, offset => Array.from(points.slice(offset, offset + 3)));
      triangles.push([vertices, rgb]);
    }
  }
  if (triangles.length === 0) {
    throw Error("В STEP-файле нет трёхмерной геометрии.");
  }
  return triangles;
}

async function main() {
  const source = fs.readFileSync(0);
  const report = message => process.stderr.write(String(message) + "\n");
  const kernel = await openCascade({ print: report, printErr: report });
  const model = kernel.ReadStepFile(source, {
    linearUnit: "millimeter",
    linearDeflectionType: "bounding_box_ratio",
    linearDeflection: 0.004,
    angularDeflection: 0.5,
  });
  if (!model.success) {
    throw Error("Не удалось прочитать геометрию STEP.");
  }
  process.stdout.write(JSON.stringify(buildTriangles(model.meshes)));
}

main().catch(error => {
  process.stderr.write(error.message);
  process.exitCode = 1;
});
