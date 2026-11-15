// Locate workbench sources independently of their folder under src/.
// Test harnesses key mocks and stubs on './<basename>' specifiers; sourceSpecifier
// checks that a relative import really resolves from the importing file, then
// returns that stable key. Source basenames must therefore stay unique.
const fs = require('node:fs')
const path = require('node:path')

const sourceRoot = path.resolve(__dirname, '../src')
const EXTENSIONS = ['', '.ts', '.tsx']
let index

function sources() {
  if (index) return index
  const found = new Map()
  const walk = directory => {
    for (const entry of fs.readdirSync(directory, {withFileTypes: true})) {
      const file = path.join(directory, entry.name)
      if (entry.isDirectory()) walk(file)
      else if (found.has(entry.name)) throw new Error(`Duplicate workbench source basename ${entry.name}: ${found.get(entry.name)} and ${file}`)
      else found.set(entry.name, file)
    }
  }
  walk(sourceRoot)
  index = found
  return index
}

function sourceFile(name) {
  const file = sources().get(name)
  if (!file) throw new Error(`Unknown workbench source ${name}`)
  return file
}

function resolveImport(importer, specifier) {
  const base = path.resolve(path.dirname(sourceFile(importer)), specifier)
  const file = EXTENSIONS.map(extension => base + extension).find(candidate => fs.existsSync(candidate) && fs.statSync(candidate).isFile())
  if (!file) throw new Error(`Unresolved import ${specifier} from ${importer}`)
  return file
}

function sourceSpecifier(importer, specifier) {
  if (!specifier.startsWith('./') && !specifier.startsWith('../')) return specifier
  resolveImport(importer, specifier)
  return './' + path.basename(specifier)
}

module.exports = {sourceRoot, sources, sourceFile, resolveImport, sourceSpecifier}
