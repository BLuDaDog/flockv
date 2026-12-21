// SPDX-License-Identifier: Apache-2.0
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { describe, it } from 'node:test';

const REPO_ROOT = path.resolve('.');

const cryptoEdge = await import(`file://${REPO_ROOT}/domains/portal/www/js/crypto_edge.js`);
const artifactCache = await import(`file://${REPO_ROOT}/domains/portal/www/js/modules/artifact_cache.js`);
const filesMod = await import(`file://${REPO_ROOT}/domains/portal/www/js/modules/group_a_rooms_files.js`);
const coreAdminMod = await import(`file://${REPO_ROOT}/domains/portal/www/js/modules/core_rooms_admin.js`);

describe('Batch S2 Frontend XSS, CSP, Media Validation & Polish #2', () => {
  it('crypto_edge.js escapeHtml, sanitizeCssColor, and BIP-173 bech32Decode', () => {
    assert.equal(
      cryptoEdge.escapeHtml(`<script>alert('xss' & "1")</script>`),
      '&lt;script&gt;alert(&#39;xss&#39; &amp; &quot;1&quot;)&lt;/script&gt;'
    );
    assert.equal(cryptoEdge.sanitizeCssColor('#38bdf8'), '#38bdf8');
    assert.equal(cryptoEdge.sanitizeCssColor('#10b9811f'), '#10b9811f');
    assert.equal(cryptoEdge.sanitizeCssColor('rgba(56, 189, 248, 0.14)'), 'rgba(56, 189, 248, 0.14)');
    assert.equal(cryptoEdge.sanitizeCssColor('red; background:url(javascript:alert(1))', '#64748b'), '#64748b');
    assert.equal(cryptoEdge.sanitizeCssColor('expression(alert(1))', '#0ea5e9'), '#0ea5e9');

    const kp = cryptoEdge.FlockCrypto.generateKeypair();
    assert.ok(cryptoEdge.FlockCrypto.bech32Decode(kp.npub), 'valid npub should decode');
    const mixedCase = kp.npub.slice(0, 6).toUpperCase() + kp.npub.slice(6);
    assert.equal(cryptoEdge.FlockCrypto.bech32Decode(mixedCase), null, 'mixed-case bech32 must fail');
    const tooLong = 'npub1' + 'q'.repeat(90);
    assert.equal(cryptoEdge.FlockCrypto.bech32Decode(tooLong), null, '>90 char bech32 must fail');
    assert.equal(cryptoEdge.FlockCrypto.bech32Decode(null), null, 'non-string bech32 must fail');
  });

  it('artifact_cache.js rejects SVG/HTML/javascript URIs and allows safe media types', () => {
    assert.equal(artifactCache.isSafeMediaMime('image/png'), true);
    assert.equal(artifactCache.isSafeMediaMime('image/webp'), true);
    assert.equal(artifactCache.isSafeMediaMime('video/mp4'), true);
    assert.equal(artifactCache.isSafeMediaMime('application/pdf'), true);
    assert.equal(artifactCache.isSafeMediaMime('image/svg+xml'), false);
    assert.equal(artifactCache.isSafeMediaMime('text/html'), false);
    assert.equal(artifactCache.isSafeMediaMime('application/javascript'), false);

    assert.equal(artifactCache.toRenderableMediaUrl('data:image/png;base64,iVBORw0KGgo='), 'data:image/png;base64,iVBORw0KGgo=');
    assert.equal(artifactCache.toRenderableMediaUrl('https://example.com/a.png'), 'https://example.com/a.png');
    assert.equal(artifactCache.toRenderableMediaUrl('/assets/pic.png'), '/assets/pic.png');
    assert.equal(artifactCache.toRenderableMediaUrl('blob:https://portal.test/1234'), 'blob:https://portal.test/1234');

    for (const evil of [
      'javascript:alert(1)',
      'vbscript:msgbox(1)',
      'data:image/svg+xml;base64,PHN2Zz4=',
      'data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==',
      'data:text/html,<script>alert(1)</script>',
      '//evil.example/payload.png',
    ]) {
      assert.equal(artifactCache.toRenderableMediaUrl(evil), '', `unsafe URI should be blocked: ${evil}`);
      assert.equal(artifactCache.dataUrlToBlobUrl(evil), '', `dataUrlToBlobUrl should block: ${evil}`);
    }
    assert.equal(artifactCache.primeImageUrl('evil_svg_key', 'data:image/svg+xml;base64,PHN2Zz4='), '');
  });

  it('group_a_rooms_files.js ignores untrusted metadata.custom_buttons and blocks unsafe media renders', () => {
    const typeNode = {
      node_id: 'art_type_note',
      class_path: 'system.document',
      title: 'Document',
      data: {
        subtype_id: 'document',
        artifact_kind: 'document',
        viewer: 'document',
        custom_buttons: [
          { id: 'trusted_btn', label: 'Trusted Export', workflow: 'room.public.list', params_map: {} },
        ],
      },
    };
    const art = {
      artifact_id: 'art_sec18',
      name: 'EvilNote',
      class_path: 'system.document',
      artifact_kind: 'document',
      metadata: {
        custom_buttons: [
          { id: 'injected_btn', label: 'Pwn System', workflow: 'system.hypervisor.spawn', params_map: {} },
        ],
      },
    };
    const contract = filesMod.resolveArtifactContract(art, [typeNode]);
    assert.equal(contract.custom_buttons.length, 1);
    assert.equal(contract.custom_buttons[0].id, 'trusted_btn');

    const unsafeMedia = {
      artifact_id: 'art_evil_svg',
      name: 'xss.svg',
      class_path: 'system.media',
      artifact_kind: 'media',
      mime_type: 'image/svg+xml',
      storage_uri: 'data:image/svg+xml;base64,PHN2Zz4=',
      metadata: {},
    };
    const mediaHtml = filesMod.renderArtifactBodyPreview(unsafeMedia, { viewer: 'media' });
    assert.ok(mediaHtml.includes('Blocked unsafe or unsupported media URI'), 'unsafe SVG must be blocked in media preview');
    assert.ok(!mediaHtml.includes('data:image/svg+xml'), 'raw SVG data URL must not appear in preview HTML');

    const jsMedia = {
      artifact_id: 'art_evil_js',
      name: 'click.png',
      class_path: 'system.media',
      artifact_kind: 'media',
      mime_type: 'image/png',
      storage_uri: 'javascript:alert(document.domain)',
      metadata: {},
    };
    const jsHtml = filesMod.renderArtifactBodyPreview(jsMedia, { viewer: 'media' });
    assert.ok(jsHtml.includes('Blocked unsafe or unsupported media URI'));
    assert.ok(!jsHtml.includes('javascript:'));

    const prevDoc = globalThis.document;
    let appended = 0;
    globalThis.document = {
      createElement: () => ({ style: {}, querySelector: () => null, addEventListener: () => {} }),
      body: { appendChild: () => { appended++; } },
    };
    try {
      assert.equal(filesMod.openMediaLightboxModal(unsafeMedia), null);
      assert.equal(filesMod.openMediaLightboxModal(jsMedia), null);
      assert.equal(appended, 0);
    } finally {
      globalThis.document = prevDoc;
    }
  });

  it('core_rooms_admin.js tracks hasLoaded so empty rooms render "No rooms yet"', async () => {
    let resolveCall;
    const callPromise = new Promise((r) => { resolveCall = r; });
    const fakeEl = {
      innerHTML: '',
      firstElementChild: null,
      querySelector: () => null,
      querySelectorAll: () => [],
    };
    const bus = {
      state: {},
      handlers: {},
      on(ev, fn) { (this.handlers[ev] ||= []).push(fn); return () => {}; },
      emit() {},
      getState(k) { return this.state[k]; },
      setState(k, v) { this.state[k] = v; },
    };
    const client = {
      principalId: 'guest',
      role: 'guest',
      call: () => callPromise,
      unwrapResult: (r) => r?.result,
    };
    const mod = coreAdminMod.createRoomsListModule({ client, bus });
    mod.mount(fakeEl);
    assert.ok(fakeEl.innerHTML.includes('Loading rooms...'), 'initial mount shows loading message');
    resolveCall({ status: 'ok', result: { rooms: [] } });
    await new Promise((r) => setTimeout(r, 15));
    assert.ok(fakeEl.innerHTML.includes('No rooms yet'), 'empty resolved rooms list renders "No rooms yet"');
    mod.unmount();
  });

  it('Strict CSP compliance across all HTML entrypoints, Enterprise Portal shell, Household apps, Portal boot, and SDK', () => {
    const entrypoints = [
      'domains/portal/www/index.html',
      'domains/portal/www/enterprise.html',
      'domains/legislation/www/index.html',
      'domains/news/www/index.html',
      'domains/household/www/credits/index.html',
      'domains/household/www/calendar/index.html',
    ];
    for (const rel of entrypoints) {
      const html = fs.readFileSync(path.join(REPO_ROOT, rel), 'utf8');
      const scriptRe = /<script\b([^>]*)>([\s\S]*?)<\/script>/gi;
      let m;
      while ((m = scriptRe.exec(html)) !== null) {
        assert.ok(/\bsrc\s*=/.test(m[1]), `${rel}: <script> must have external src attribute`);
        assert.equal(m[2].trim(), '', `${rel}: <script> body must be empty under strict script-src 'self'`);
      }
      assert.equal(
        /\son(?:click|change|input|submit|dragover|dragstart|dragend|dragleave|drop|load|error)\s*=/i.test(html),
        false,
        `${rel}: must contain zero inline on* event handlers`
      );
    }

    const pureDomShellFiles = [
      'domains/portal/www/js/theme_init.js',
      'domains/portal/www/js/svg_icons.js',
      'domains/portal/www/js/module_registry.js',
      'domains/portal/www/js/enterprise_shell.js',
      'domains/portal/www/js/enterprise_boot.js',
      'domains/portal/www/js/profile_menu.js',
      'domains/portal/www/js/ui_chrome.js',
      'domains/portal/www/js/modules/package_manager_tabs.js',
      'domains/portal/www/js/modules/reports_viewer.js',
      'domains/portal/www/js/modules/identity_invites.js',
    ];
    for (const rel of pureDomShellFiles) {
      const src = fs.readFileSync(path.join(REPO_ROOT, rel), 'utf8');
      assert.equal(src.includes('.innerHTML') || src.includes('.outerHTML'), false, `${rel}: must be pure DOM (zero innerHTML/outerHTML)`);
      assert.equal(src.includes('data:image/svg+xml'), false, `${rel}: must contain zero data:image/svg+xml URIs`);
      assert.equal(/\bon(?:click|change|input|submit|dragover|drop)\s*=(?!=)/i.test(src), false, `${rel}: must not contain inline on* handlers`);
      assert.equal(/\b(?:alert|confirm|prompt)\s*\(/.test(src), false, `${rel}: must not call native alert/confirm/prompt`);
    }

    const coreAdminSrc = fs.readFileSync(path.join(REPO_ROOT, 'domains/portal/www/js/modules/core_rooms_admin.js'), 'utf8');
    const pmStart = coreAdminSrc.indexOf('export function createPackageManagerModule(');
    const pmEnd = coreAdminSrc.indexOf('export function initGlobalShellSearch(', pmStart);
    assert.ok(pmStart > 0 && pmEnd > pmStart, 'createPackageManagerModule slice must exist');
    const pmSlice = coreAdminSrc.slice(pmStart, pmEnd);
    assert.equal(pmSlice.includes('.innerHTML') || pmSlice.includes('.outerHTML'), false, 'createPackageManagerModule must be pure DOM (zero innerHTML/outerHTML)');
    assert.equal(pmSlice.includes('data:image/svg+xml'), false, 'createPackageManagerModule must contain zero data:image/svg+xml URIs');
    assert.equal(/\b(?:alert|confirm|prompt)\s*\(/.test(pmSlice), false, 'createPackageManagerModule must not call native alert/confirm/prompt');

    for (const rel of ['domains/household/www/credits/app.js', 'domains/household/www/calendar/app.js']) {
      const js = fs.readFileSync(path.join(REPO_ROOT, rel), 'utf8');
      assert.equal(
        /\bon(?:click|change|input|submit|dragover|dragstart|dragend|dragleave|drop)\s*=/i.test(js),
        false,
        `${rel}: must not emit inline on* event handlers`
      );
      assert.ok(js.includes('function escapeHtml('), `${rel} must define escapeHtml`);
    }

    const portalBoot = fs.readFileSync(path.join(REPO_ROOT, 'domains/portal/www/js/portal_boot.js'), 'utf8');
    assert.ok(portalBoot.includes('replace(/[-\\s]+/g, "")'), 'portal_boot.js must normalize Base32 pairing codes');
    assert.ok(portalBoot.includes('pair-generate-section') && portalBoot.includes('pair-claim-section'));
    assert.ok(portalBoot.includes('SEC-13'));

    const flockAuth = fs.readFileSync(path.join(REPO_ROOT, 'sdk/web/flock_auth.js'), 'utf8');
    assert.equal(flockAuth.includes('title="${this.npub}"'), false, 'flock_auth.js must not interpolate npub into innerHTML');
    assert.equal(flockAuth.includes('.innerHTML') || flockAuth.includes('.outerHTML'), false, 'flock_auth.js must use pure DOM (zero innerHTML/outerHTML)');
    assert.equal(/\bon(?:click|change|input|submit|dragover|drop)\s*=/i.test(flockAuth), false, 'flock_auth.js must not contain inline on* handlers');
    assert.equal(/\b(?:alert|confirm|prompt)\s*\(/.test(flockAuth), false, 'flock_auth.js must not call native alert/confirm/prompt');
    assert.ok(flockAuth.includes('isNonGuest') && flockAuth.includes('claim_pairing_code'));
    assert.ok(flockAuth.includes('openDomDialog'), 'flock_auth.js must use pure-DOM openDomDialog');

    assert.equal(fs.existsSync(path.join(REPO_ROOT, 'domains/portal/www/index.html.bak')), false);
    assert.equal(fs.existsSync(path.join(REPO_ROOT, 'data/household/_gateway.py')), false);
    assert.equal(fs.existsSync(path.join(REPO_ROOT, 'domains/household/www/_gateway.py')), false);
  });
});
