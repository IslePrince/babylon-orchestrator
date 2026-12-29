/**
 * sets.js — Per-chapter set list & editor.
 * Mirrors characters.js structure: list cards with reference-image thumbnails,
 * inline edit modal, generate-reference modal.
 */

const Sets = {

  slug: null,
  chapters: [],          // [{chapter_id, title, set_count, sets: [...]}, ...]
  selectedChapter: '',   // empty = all chapters

  async init(slug) {
    Sets.slug = slug;
    await Sets._reload();
    Sets._populateChapterSelect();
    Sets._render();
  },

  async _reload() {
    try {
      Sets.chapters = await App.api('GET', `/api/${Sets.slug}/sets`);
    } catch (e) {
      Sets.chapters = [];
    }
  },

  _populateChapterSelect() {
    const sel = document.getElementById('sets-chapter-select');
    if (!sel) return;
    const opts = ['<option value="">All chapters</option>'];
    Sets.chapters.forEach(ch => {
      const lbl = `${ch.title || ch.chapter_id} (${ch.set_count})`;
      opts.push(`<option value="${App.escapeHtml(ch.chapter_id)}">${App.escapeHtml(lbl)}</option>`);
    });
    sel.innerHTML = opts.join('');
    sel.value = Sets.selectedChapter;
  },

  selectChapter(chapterId) {
    Sets.selectedChapter = chapterId || '';
    Sets._render();
  },

  _filteredChapters() {
    if (!Sets.selectedChapter) return Sets.chapters;
    return Sets.chapters.filter(ch => ch.chapter_id === Sets.selectedChapter);
  },

  _render() {
    const grid = document.getElementById('sets-grid');
    const empty = document.getElementById('sets-empty');
    const designBtn = document.getElementById('sets-design-btn');
    if (!grid) return;

    const filtered = Sets._filteredChapters();
    const totalSets = filtered.reduce((sum, ch) => sum + (ch.set_count || 0), 0);

    // "Design Sets" button is only shown when a single chapter is selected
    if (designBtn) {
      if (Sets.selectedChapter) {
        designBtn.classList.remove('hidden');
        designBtn.textContent = totalSets > 0 ? 'Redesign Sets' : 'Design Sets';
      } else {
        designBtn.classList.add('hidden');
      }
    }

    // Show empty state when a chapter is selected and has no sets
    if (Sets.selectedChapter && totalSets === 0) {
      empty.classList.remove('hidden');
      grid.innerHTML = '';
      return;
    }
    empty.classList.add('hidden');

    if (filtered.length === 0) {
      grid.innerHTML = `
        <div class="text-center py-12 text-gray-600">
          No chapters yet. Run the Ingest stage first to create chapters.
        </div>`;
      return;
    }

    grid.innerHTML = filtered.map(ch => Sets._renderChapter(ch)).join('');
  },

  _renderChapter(ch) {
    const sets = ch.sets || [];
    const cards = sets.length === 0
      ? `<div class="card p-6 text-center text-gray-600 text-sm">
           No sets for this chapter. Use the chapter selector and click "Design Sets".
         </div>`
      : `<div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
           ${sets.map(s => Sets._renderCard(ch.chapter_id, s)).join('')}
         </div>`;

    return `
      <div>
        <div class="flex items-baseline justify-between mb-3">
          <h3 class="text-base font-semibold text-gray-100">
            ${App.escapeHtml(ch.title || ch.chapter_id)}
          </h3>
          <span class="text-xs text-gray-500">${ch.set_count} set${ch.set_count === 1 ? '' : 's'}</span>
        </div>
        ${cards}
      </div>
    `;
  },

  _renderCard(chapterId, s) {
    const sid = s.set_id;
    const palette = (s.palette || []).slice(0, 4);
    const sceneRefs = (s.scene_refs || []).slice(0, 3);
    const refImageBlock = s.has_reference_image
      ? `<div class="mb-3 rounded overflow-hidden aspect-video bg-gray-800 relative group cursor-pointer"
              onclick="event.stopPropagation(); Sets.generateReference('${App.escapeHtml(chapterId)}', '${App.escapeHtml(sid)}')">
           <img src="/api/${Sets.slug}/chapter/${encodeURIComponent(chapterId)}/set/${encodeURIComponent(sid)}/reference-image?t=${Date.now()}"
                alt="${App.escapeHtml(s.name || sid)}"
                class="w-full h-full object-cover" />
           <div class="absolute inset-0 bg-black/60 opacity-0 group-hover:opacity-100 transition-opacity flex items-center justify-center">
             <span class="text-xs text-white">Regenerate Reference</span>
           </div>
         </div>`
      : `<div class="mb-3 rounded aspect-video bg-gray-800/50 border border-dashed border-gray-700 cursor-pointer
                    flex items-center justify-center hover:border-babylon-500 transition-colors"
              onclick="event.stopPropagation(); Sets.generateReference('${App.escapeHtml(chapterId)}', '${App.escapeHtml(sid)}')">
           <div class="text-center">
             <div class="text-gray-600 text-2xl mb-1">+</div>
             <div class="text-xs text-gray-600">Generate Reference</div>
           </div>
         </div>`;

    return `
      <div class="card p-4 cursor-pointer hover:ring-1 hover:ring-babylon-500 transition-all"
           onclick="Sets.openEditor('${App.escapeHtml(chapterId)}', '${App.escapeHtml(sid)}')">
        <div class="flex items-start justify-between mb-2">
          <h4 class="text-sm font-semibold text-gray-200">${App.escapeHtml(s.name || sid)}</h4>
          <span class="badge badge-draft">${App.escapeHtml(s.type || 'set')}</span>
        </div>
        <div class="text-xs text-gray-600 mb-2 font-mono">${App.escapeHtml(sid)}</div>
        ${refImageBlock}
        ${s.description ? `<p class="text-xs text-gray-400 mb-2 leading-relaxed">${App.escapeHtml(s.description)}</p>` : ''}
        ${s.lighting ? `<div class="text-xs text-gray-500 mb-2"><span class="text-gray-600 uppercase text-[10px]">Lighting:</span> ${App.escapeHtml(s.lighting)}</div>` : ''}
        ${palette.length ? `
          <div class="flex items-center gap-1 flex-wrap mb-2">
            ${palette.map(p => `<span class="text-[10px] px-1.5 py-0.5 rounded bg-gray-800 text-gray-400">${App.escapeHtml(p)}</span>`).join('')}
          </div>` : ''}
        ${sceneRefs.length ? `<div class="text-[10px] text-gray-600">Used in: ${sceneRefs.map(App.escapeHtml).join(', ')}</div>` : ''}
      </div>
    `;
  },

  // ── Edit modal ─────────────────────────────────────────────

  async openEditor(chapterId, setId) {
    let s;
    try {
      s = await App.api('GET', `/api/${Sets.slug}/chapter/${encodeURIComponent(chapterId)}/set/${encodeURIComponent(setId)}`);
    } catch (e) {
      App.showToast('Failed to load set', 'error');
      return;
    }
    const palette = (s.palette || []).join(', ');
    const props = (s.props_present || []).join(', ');
    const scenes = (s.scene_refs || []).join(', ');

    App.openModal(`
      <h3 class="text-base font-semibold text-gray-100 mb-3">
        Edit Set &mdash; ${App.escapeHtml(s.name || setId)}
        <span class="ml-2 text-xs text-gray-600 font-mono">${App.escapeHtml(setId)}</span>
      </h3>
      <div class="space-y-3 max-h-[60vh] overflow-y-auto pr-2">
        <div>
          <label class="text-xs text-gray-500 uppercase mb-1 block">Name</label>
          <input id="set-name" value="${App.escapeHtml(s.name || '')}"
                 class="w-full bg-gray-800 border border-gray-700 rounded p-2 text-sm text-gray-200 focus:outline-none focus:ring-1 focus:ring-babylon-500" />
        </div>
        <div>
          <label class="text-xs text-gray-500 uppercase mb-1 block">Type</label>
          <select id="set-type"
                  class="w-full bg-gray-800 border border-gray-700 rounded p-2 text-sm text-gray-200 focus:outline-none focus:ring-1 focus:ring-babylon-500">
            <option value="interior" ${s.type === 'interior' ? 'selected' : ''}>interior</option>
            <option value="exterior" ${s.type === 'exterior' ? 'selected' : ''}>exterior</option>
          </select>
        </div>
        <div>
          <label class="text-xs text-gray-500 uppercase mb-1 block">Description</label>
          <textarea id="set-description" rows="3"
                    class="w-full bg-gray-800 border border-gray-700 rounded p-2 text-sm text-gray-200 focus:outline-none focus:ring-1 focus:ring-babylon-500">${App.escapeHtml(s.description || '')}</textarea>
        </div>
        <div>
          <label class="text-xs text-gray-500 uppercase mb-1 block">Lighting</label>
          <textarea id="set-lighting" rows="2"
                    class="w-full bg-gray-800 border border-gray-700 rounded p-2 text-sm text-gray-200 focus:outline-none focus:ring-1 focus:ring-babylon-500">${App.escapeHtml(s.lighting || '')}</textarea>
        </div>
        <div>
          <label class="text-xs text-gray-500 uppercase mb-1 block">Architecture</label>
          <textarea id="set-architecture" rows="2"
                    class="w-full bg-gray-800 border border-gray-700 rounded p-2 text-sm text-gray-200 focus:outline-none focus:ring-1 focus:ring-babylon-500">${App.escapeHtml(s.architecture || '')}</textarea>
        </div>
        <div>
          <label class="text-xs text-gray-500 uppercase mb-1 block">Palette (comma-separated)</label>
          <input id="set-palette" value="${App.escapeHtml(palette)}"
                 class="w-full bg-gray-800 border border-gray-700 rounded p-2 text-sm text-gray-200 focus:outline-none focus:ring-1 focus:ring-babylon-500" />
        </div>
        <div>
          <label class="text-xs text-gray-500 uppercase mb-1 block">Props Present (comma-separated)</label>
          <textarea id="set-props" rows="2"
                    class="w-full bg-gray-800 border border-gray-700 rounded p-2 text-sm text-gray-200 focus:outline-none focus:ring-1 focus:ring-babylon-500">${App.escapeHtml(props)}</textarea>
        </div>
        <div>
          <label class="text-xs text-gray-500 uppercase mb-1 block">Scene Refs (comma-separated)</label>
          <input id="set-scenes" value="${App.escapeHtml(scenes)}"
                 class="w-full bg-gray-800 border border-gray-700 rounded p-2 text-sm text-gray-200 focus:outline-none focus:ring-1 focus:ring-babylon-500" />
        </div>
      </div>
      <div class="flex justify-between gap-2 mt-4">
        <button onclick="Sets.generateReference('${App.escapeHtml(chapterId)}', '${App.escapeHtml(setId)}')"
                class="text-sm text-babylon-400 hover:text-babylon-300 px-3 py-1">
          Generate Reference Image &rarr;
        </button>
        <div class="flex gap-2">
          <button onclick="App.closeModal()" class="text-sm text-gray-400 hover:text-gray-200 px-3 py-1">Cancel</button>
          <button onclick="Sets._save('${App.escapeHtml(chapterId)}', '${App.escapeHtml(setId)}')"
                  id="set-save-btn"
                  class="bg-babylon-600 hover:bg-babylon-500 text-white text-sm px-4 py-1.5 rounded transition-colors">
            Save
          </button>
        </div>
      </div>
    `);
  },

  async _save(chapterId, setId) {
    const _val = id => (document.getElementById(id) || {}).value || '';
    const _list = id => _val(id).split(',').map(x => x.trim()).filter(Boolean);
    const updates = {
      name: _val('set-name'),
      type: _val('set-type'),
      description: _val('set-description'),
      lighting: _val('set-lighting'),
      architecture: _val('set-architecture'),
      palette: _list('set-palette'),
      props_present: _list('set-props'),
      scene_refs: _list('set-scenes'),
    };
    const btn = document.getElementById('set-save-btn');
    if (btn) { btn.disabled = true; btn.textContent = 'Saving...'; }
    try {
      await App.api('PUT', `/api/${Sets.slug}/chapter/${encodeURIComponent(chapterId)}/set/${encodeURIComponent(setId)}`, updates);
      App.closeModal();
      App.showToast('Set saved', 'success');
      await Sets._reload();
      Sets._render();
    } catch (e) {
      if (btn) { btn.disabled = false; btn.textContent = 'Save'; }
    }
  },

  // ── Generate-reference modal ───────────────────────────────

  async generateReference(chapterId, setId) {
    let s;
    try {
      s = await App.api('GET', `/api/${Sets.slug}/chapter/${encodeURIComponent(chapterId)}/set/${encodeURIComponent(setId)}`);
    } catch (e) {
      App.showToast('Failed to load set', 'error');
      return;
    }
    // Build a preview prompt for the user to edit before generating.
    const palette = (s.palette || []).join(', ');
    const props = (s.props_present || []).join(', ');
    const bits = [
      'Pen, ink, and marker storyboard illustration, bold confident linework, rich saturated color washes, cinematic composition, film pre-production concept art style',
      'Establishing shot of an empty set, no characters, no people',
      s.name,
      s.description,
      s.architecture,
      props ? `Featuring: ${props}` : '',
      s.lighting,
      palette ? `${palette} color palette` : '',
      'Wide environmental composition, expressive ink linework, vivid marker color, empty set with no people',
    ].filter(Boolean);
    const promptPreview = bits.join('. ');

    App.openModal(`
      <h3 class="text-base font-semibold text-gray-100 mb-3">
        Generate Set Reference &mdash; ${App.escapeHtml(s.name || setId)}
      </h3>
      <div class="mb-3">
        <label class="text-xs text-gray-500 uppercase mb-1 block">Prompt (editable)</label>
        <textarea id="set-ref-prompt" rows="6"
                  class="w-full bg-gray-800 border border-gray-700 rounded p-2 text-sm text-gray-200 focus:outline-none focus:ring-1 focus:ring-babylon-500"
        >${App.escapeHtml(promptPreview)}</textarea>
      </div>
      <div class="mb-4">
        <label class="text-xs text-gray-500 uppercase mb-1 block">Feedback / Adjustments</label>
        <input id="set-ref-feedback" type="text" placeholder="e.g., emphasize the height of the columns, more dramatic shadow"
               class="w-full bg-gray-800 border border-gray-700 rounded p-2 text-sm text-gray-200 focus:outline-none focus:ring-1 focus:ring-babylon-500" />
      </div>
      <div class="flex justify-end gap-2">
        <button onclick="App.closeModal()" class="text-sm text-gray-400 hover:text-gray-200 px-3 py-1">Cancel</button>
        <button onclick="Sets._doGenerateReference('${App.escapeHtml(chapterId)}', '${App.escapeHtml(setId)}')"
                id="set-ref-gen-btn"
                class="bg-babylon-600 hover:bg-babylon-500 text-white text-sm px-4 py-1.5 rounded transition-colors">
          Generate
        </button>
      </div>
    `);
  },

  async _doGenerateReference(chapterId, setId) {
    const promptEl = document.getElementById('set-ref-prompt');
    const feedbackEl = document.getElementById('set-ref-feedback');
    const prompt = promptEl ? promptEl.value.trim() : '';
    const feedback = feedbackEl ? feedbackEl.value.trim() : '';
    const btn = document.getElementById('set-ref-gen-btn');
    if (btn) { btn.disabled = true; btn.textContent = 'Generating...'; }
    try {
      await App.api('POST', `/api/${Sets.slug}/chapter/${encodeURIComponent(chapterId)}/set/${encodeURIComponent(setId)}/generate-reference`, {
        prompt_override: prompt || undefined,
        feedback: feedback || undefined,
      });
      App.closeModal();
      App.showToast('Reference image generated!', 'success');
      await Sets._reload();
      Sets._render();
    } catch (e) {
      if (btn) { btn.disabled = false; btn.textContent = 'Generate'; }
    }
  },

  // ── Run the SetDesignerStage from the UI ───────────────────

  runDesigner() {
    if (!Sets.selectedChapter) {
      App.showToast('Select a chapter first', 'warning');
      return;
    }
    const chapterId = Sets.selectedChapter;
    const ch = Sets.chapters.find(c => c.chapter_id === chapterId);
    const hasExisting = (ch && ch.set_count > 0);
    const action = hasExisting ? 'Redesign' : 'Design';

    App.openModal(`
      <h3 class="text-base font-semibold text-gray-100 mb-3">${action} Sets &mdash; ${App.escapeHtml((ch && ch.title) || chapterId)}</h3>
      <p class="text-sm text-gray-400 mb-3">
        Claude will read the screenplay and design a coherent, minimal list of distinct sets for this chapter.
        ${hasExisting ? '<strong class="text-amber-400">This will overwrite the existing ' + ch.set_count + ' sets.</strong>' : ''}
      </p>
      <p class="text-xs text-gray-500 mb-4">
        After designing sets, review and edit them on this page, then approve the
        <code class="text-babylon-300">sets_to_cinematographer</code> gate before running the cinematographer.
      </p>
      <div class="flex justify-end gap-2">
        <button onclick="App.closeModal()" class="text-sm text-gray-400 hover:text-gray-200 px-3 py-1">Cancel</button>
        <button onclick="Sets._doRunDesigner('${App.escapeHtml(chapterId)}', ${hasExisting})"
                id="set-design-go-btn"
                class="bg-babylon-600 hover:bg-babylon-500 text-white text-sm px-4 py-1.5 rounded transition-colors">
          ${action} Sets
        </button>
      </div>
    `);
  },

  async _doRunDesigner(chapterId, force) {
    const btn = document.getElementById('set-design-go-btn');
    if (btn) { btn.disabled = true; btn.textContent = 'Starting...'; }
    try {
      const res = await App.api('POST', `/api/${Sets.slug}/stages/run`, {
        stage: 'set_designer',
        chapter_id: chapterId,
        force: !!force,
      });
      App.closeModal();
      App.showToast('Set designer started — see Active Jobs panel', 'info');
      // Reload after a delay so the user can see the new sets when the job finishes
      if (typeof StageRunner !== 'undefined' && StageRunner.attach) {
        StageRunner.attach(res.job_id, async () => {
          await Sets._reload();
          Sets._populateChapterSelect();
          Sets._render();
        });
      } else {
        setTimeout(async () => { await Sets._reload(); Sets._render(); }, 8000);
      }
    } catch (e) {
      if (btn) { btn.disabled = false; btn.textContent = 'Design Sets'; }
    }
  },

};
