// Derives the routes that render the components changed on this branch (TypeScript compiler, no regex over code).
const ts = require("typescript");
const fs = require("fs");
const path = require("path");
const {execSync} = require("child_process");

const walk = d => fs.readdirSync(d, {withFileTypes: true}).flatMap(e =>
  e.isDirectory() ? walk(path.join(d, e.name)) : [path.join(d, e.name)]);

module.exports = function derive(root, base) {
  const src = path.join(root, "petclinic-frontend/src/app");
  const changed = execSync(`git diff --name-only ${base}...HEAD`, {cwd: root}).toString().split("\n")
    .filter(f => f.startsWith("petclinic-frontend/src/app/") && !f.endsWith(".spec.ts") && !f.includes("generated"))
    .map(f => path.join(root, f));
  const comps = {}; // class -> {selector, template, files}
  const routes = []; // {path, component}
  for (const f of walk(src).filter(f => f.endsWith(".ts") && !f.endsWith(".spec.ts"))) {
    const sf = ts.createSourceFile(f, fs.readFileSync(f, "utf8"), ts.ScriptTarget.Latest, true);
    const lit = n => n && (ts.isStringLiteral(n) || ts.isNoSubstitutionTemplateLiteral(n)) ? n.text : undefined;
    const prop = (o, name) => o.properties.find(p => p.name && p.name.getText() === name);
    const done = new Set();
    const collectRoute = (o, parent) => {
      done.add(o);
      const p = prop(o, "path"), c = prop(o, "component"), ch = prop(o, "children");
      const full = [parent, lit(p.initializer) || ""].filter(Boolean).join("/");
      if (c) routes.push({path: "/" + full, component: c.initializer.getText()});
      if (ch && ts.isArrayLiteralExpression(ch.initializer))
        ch.initializer.elements.filter(ts.isObjectLiteralExpression).forEach(e => collectRoute(e, full));
    };
    const visit = n => {
      if (ts.isClassDeclaration(n) && n.name) {
        for (const d of (ts.getDecorators(n) || [])) {
          const call = d.expression;
          const a = call.arguments && call.arguments[0];
          if (call.expression && call.expression.getText() === "Component" && a) {
            const sel = prop(a, "selector"), tu = prop(a, "templateUrl"), t = prop(a, "template");
            let template = "";
            const tpath = tu && path.join(path.dirname(f), lit(tu.initializer));
            if (tpath && fs.existsSync(tpath)) template = fs.readFileSync(tpath, "utf8");
            if (t) template = lit(t.initializer) || t.initializer.getText();
            comps[n.name.text] = {selector: sel && lit(sel.initializer), template, files: [f, tpath].filter(Boolean)};
          }
        }
      }
      if (ts.isObjectLiteralExpression(n) && !done.has(n) && prop(n, "path")) collectRoute(n, "");
      ts.forEachChild(n, visit);
    };
    visit(sf);
  }
  const parents = name => Object.entries(comps)
    .filter(([k, c]) => k !== name && comps[name].selector && c.template.includes("<" + comps[name].selector))
    .map(([k]) => k);
  const start = Object.entries(comps).filter(([, c]) => c.files.some(x => changed.includes(x))).map(([k]) => k);
  const seen = new Set(start), queue = [...start];
  while (queue.length) { // climb past routed ancestors, to every one
    const n = queue.pop();
    for (const p of parents(n)) if (!seen.has(p)) { seen.add(p); queue.push(p); }
  }
  return [...new Set(routes.filter(r => seen.has(r.component)).map(r => r.path.replace(/\/+/g, "/")))];
};
