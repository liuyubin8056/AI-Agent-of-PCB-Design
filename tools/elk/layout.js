// Run ELK's layered layout on a graph JSON and write the result.
// usage: node layout.js <graph.json> <out.json>
const fs = require("fs");
const ELK = require("elkjs");

const elk = new ELK();
const graphFile = process.argv[2];
const outFile = process.argv[3];

const graph = JSON.parse(fs.readFileSync(graphFile, "utf8"));
const options = graph.layoutOptions || {};
// elkjs ignores `graph.layoutOptions` unless it is also passed as the second
// argument; without this the importer throws "Cannot read properties of null".
elk
  .layout(graph, { layoutOptions: options })
  .then((result) => {
    fs.writeFileSync(outFile, JSON.stringify(result));
  })
  .catch((err) => {
    console.error("elk layout failed:", err && err.message ? err.message : err);
    process.exit(1);
  });
