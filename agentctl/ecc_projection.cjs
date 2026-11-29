// Invoked only by the operator's explicit ecc-handoff command on a trusted checkout.
const path = require('node:path');
const [repoRoot, profileId, target, ...include] = process.argv.slice(1);
const {buildResponse} = require(path.join(repoRoot, 'scripts/profile.js'));
const {compileContextProfileWithRegistry} = require(path.join(repoRoot, 'scripts/lib/context-profiles.js'));
const options = {repoRoot, profileId, target, selectionMode: 'manual', include, exclude: []};
const {plan, registry} = compileContextProfileWithRegistry(options);
const inspection = buildResponse({command: 'carrier', id: profileId, target, selectionMode: 'manual',
                                  include, exclude: []}, repoRoot);
const c = inspection.carrier;
if (registry.schemaVersion !== 'ecc.context-registry.v1' || plan.schemaVersion !== 'ecc.context-plan.v1' ||
    inspection.schemaVersion !== 'ecc.profile-inspection.v1' || c.schemaVersion !== 'ecc.context-carrier.v1' ||
    plan.active !== false || plan.disposition !== 'proposed' || registry.registryDigest !== c.registryDigest ||
    ['planDigest', 'profileDigest', 'compilerDigest', 'registryDigest', 'profileId', 'target', 'selectionMode']
      .some(key => plan[key] !== c[key]) || JSON.stringify(plan.selectedIds) !== JSON.stringify(c.selectedIds)) {
  throw new Error('ECC schema or registry/plan/carrier binding changed');
}
const byId = new Map(registry.entries.map(entry => [entry.id, entry]));
const entries = c.entries.map(entry => {
  const source = byId.get(entry.id);
  if (!source || source.contentDigest !== entry.contentDigest || source.sourcePath !== entry.sourcePath ||
      JSON.stringify(source.requiredResources) !== JSON.stringify(entry.requiredResources)) {
    throw new Error('ECC resource bindings changed for ' + entry.id);
  }
  return {...entry, ownerModuleId: source.ownerModuleId, description: source.description, resources: source.resources};
});
const {files, entries: carrierEntries, schemaVersion, ...bindings} = c;
process.stdout.write(JSON.stringify({...bindings, schemaVersion: 'glass.ecc-handoff.v1',
  inspectionStatus: inspection.status, activation: inspection.activation, sourceDigests: registry.sourceDigests,
  entries}));
