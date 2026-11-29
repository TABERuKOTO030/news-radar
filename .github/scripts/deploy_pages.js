// Upload site/ as a Pages artifact and deploy it. Safe to call many times in one job
// (unique artifact name + pages_build_version each time). Never prints tokens.
'use strict';
const crypto = require('crypto');
const fs = require('fs');
const os = require('os');
const path = require('path');
const { execFileSync } = require('child_process');
const core = require('@actions/core');
const github = require('@actions/github');
const { DefaultArtifactClient } = require('@actions/artifact');

const FINAL = new Set([
  'deployment_failed',
  'deployment_perms_error',
  'deployment_content_failed',
  'deployment_cancelled',
  'deployment_lost'
]);

async function main() {
  const site = path.resolve(process.argv[2] || 'site');
  const token = process.env.GITHUB_TOKEN;
  if (!token) throw new Error('GITHUB_TOKEN missing');
  if (!fs.existsSync(path.join(site, 'index.html'))) throw new Error('site/index.html missing');
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'nr-pages-'));
  const tar = path.join(tmp, 'artifact.tar');
  execFileSync('tar', [
    '--dereference', '--hard-dereference',
    '--directory', site, '-cf', tar,
    '--exclude=.git', '--exclude=.github', '.'
  ], { stdio: 'inherit' });

  const stamp = String(Date.now());
  const name = `github-pages-${stamp}`;
  const client = new DefaultArtifactClient();
  const uploaded = await client.uploadArtifact(name, [tar], tmp, { retentionDays: 1 });
  const artifactId = uploaded.id || uploaded.artifactId;
  if (!artifactId) throw new Error('artifact upload returned no id');
  console.log(`uploaded ${name} artifact_id=${artifactId} size=${uploaded.size || '?'}`);

  const idToken = await core.getIDToken();
  const buildVersion = crypto
    .createHash('sha1')
    .update(`${process.env.GITHUB_SHA || ''}:${stamp}:${process.env.GITHUB_RUN_ID || ''}:${process.env.GITHUB_RUN_ATTEMPT || ''}`)
    .digest('hex');

  const octokit = github.getOctokit(token);
  const [owner, repo] = process.env.GITHUB_REPOSITORY.split('/');
  const created = await octokit.request('POST /repos/{owner}/{repo}/pages/deployments', {
    owner, repo,
    artifact_id: artifactId,
    pages_build_version: buildVersion,
    oidc_token: idToken
  });
  const deploymentId = created.data.id || (created.data.status_url || '').split('/').pop() || buildVersion;
  console.log(`created pages deployment ${deploymentId}`);

  const start = Date.now();
  while (Date.now() - start < 600000) {
    await new Promise(r => setTimeout(r, 5000));
    const st = await octokit.request('GET /repos/{owner}/{repo}/pages/deployments/{deploymentId}', {
      owner, repo, deploymentId
    });
    const status = st.data.status;
    console.log('pages status:', status);
    if (status === 'succeed') return;
    if (FINAL.has(status)) throw new Error('pages deploy ' + status);
  }
  throw new Error('pages deploy timeout');
}

main().catch(err => {
  console.error(String(err && err.message ? err.message : err));
  process.exit(1);
});
