/* ============================================
   Dify Plugin Offline Tool - Main Application JS
   ============================================ */

// ==================== State ====================
const state = {
    currentPage: 'marketplace',
    searchPage: 1,
    searchTotal: 0,
    searchPageSize: 50,
    downloadedPlugins: [],    // {filename, path, size, name, author, version}
    localFiles: [],           // {filename, path, size}
    selectedForPackage: [],   // paths
    exports: [],              // {filename, path, size, modified}
    connected: false,
    difyConfig: { base_url: '', api_key: '', auth_type: 'console' },
    installedPlugins: [],
};

let searchTimer = null;

// ==================== Init ====================
document.addEventListener('DOMContentLoaded', () => {
    loadSystemInfo();
    checkDeps();
    refreshExports();
    refreshDownloadedFiles();
    // 页面加载后自动获取插件市场列表
    searchMarketplace();
    // 初始化认证方式 UI
    updateAuthHint();
});

// ==================== Navigation ====================
function switchPage(page) {
    state.currentPage = page;
    document.querySelectorAll('.page').forEach(p => p.classList.remove('active'));
    document.querySelectorAll('.nav-item').forEach(n => n.classList.remove('active'));

    const pageEl = document.getElementById(`page-${page}`);
    const navEl = document.querySelector(`.nav-item[data-page="${page}"]`);

    if (pageEl) pageEl.classList.add('active');
    if (navEl) navEl.classList.add('active');

    const titles = {
        marketplace: '插件市场',
        export: '离线打包',
        import: '导入部署',
        manage: '本地管理',
    };
    document.getElementById('pageTitle').textContent = titles[page] || '';

    if (page === 'manage') {
        loadSystemInfo();
        checkDeps();
        refreshExports();
        loadProxyConfig();
    }
    if (page === 'import') {
        refreshExports();
    }
    if (page === 'export') {
        refreshDownloadedFiles();
    }
}

function toggleSidebar() {
    document.getElementById('sidebar').classList.toggle('open');
}

// ==================== API Helper ====================
async function api(url, options = {}) {
    try {
        const resp = await fetch(url, {
            headers: { 'Content-Type': 'application/json', ...options.headers },
            ...options,
        });
        const data = await resp.json();
        return data;
    } catch (e) {
        console.error('API Error:', e);
        return { success: false, message: `请求失败: ${e.message}` };
    }
}

// ==================== Toast ====================
function showToast(message, type = 'info', duration = 4000) {
    const container = document.getElementById('toastContainer');
    const toast = document.createElement('div');
    toast.className = `toast ${type}`;

    const icons = {
        success: '✓',
        error: '✕',
        warning: '⚠',
        info: 'ℹ',
    };

    toast.innerHTML = `
        <span style="font-weight:600;font-size:15px;">${icons[type] || 'ℹ'}</span>
        <span style="flex:1;color:var(--text-primary)">${message}</span>
    `;

    container.appendChild(toast);
    setTimeout(() => {
        toast.style.opacity = '0';
        toast.style.transform = 'translateX(40px)';
        toast.style.transition = 'all 0.3s ease';
        setTimeout(() => toast.remove(), 300);
    }, duration);
}

// ==================== Modal ====================
function openModal(title, bodyHtml) {
    document.getElementById('modalTitle').textContent = title;
    document.getElementById('modalBody').innerHTML = bodyHtml;
    document.getElementById('pluginModal').classList.remove('hidden');
}

function closeModal(e) {
    if (e && e.target !== e.currentTarget) return;
    document.getElementById('pluginModal').classList.add('hidden');
}

// ==================== System Info ====================
async function loadSystemInfo() {
    const data = await api('/api/system/info');
    if (data.os) {
        document.getElementById('infoOS').textContent = `${data.os} ${data.os_version || ''}`;
        document.getElementById('infoPython').textContent = data.python_version;
        document.getElementById('infoArch').textContent = data.architecture;
        document.getElementById('infoWorkDir').textContent = data.work_dir;
        document.getElementById('workDir').textContent = data.work_dir;
    }
}

async function checkDeps() {
    const data = await api('/api/system/dependencies');
    const list = document.getElementById('depList');
    if (!data) return;

    const deps = [
        { key: 'python', name: 'Python', desc: 'Python 运行环境', canInstall: false },
        { key: 'pip', name: 'pip', desc: 'Python 包管理器', canInstall: false },
        { key: 'uv', name: 'uv', desc: '现代 Python 包管理器（处理 pyproject.toml 插件需要）', canInstall: true },
    ];

    list.innerHTML = deps.map(dep => {
        const ok = data[dep.key];
        const installBtn = (!ok && dep.canInstall)
            ? `<button class="btn btn-sm btn-outline" onclick="installDep('${dep.key}', this)" style="margin-left:8px;">安装</button>`
            : '';
        return `
            <div class="dep-item">
                <span class="dep-status ${ok ? 'ok' : 'missing'}"></span>
                <span class="dep-name">${dep.name}</span>
                <span style="font-size:12px;color:var(--text-muted)">${dep.desc}</span>
                <span class="dep-label ${ok ? 'ok' : 'missing'}">${ok ? '已安装' : '未安装'}</span>
                ${installBtn}
            </div>
        `;
    }).join('');
}

async function installDep(name, btnEl) {
    if (btnEl) {
        btnEl.disabled = true;
        btnEl.textContent = '安装中...';
    }
    showToast(`正在安装 ${name}...`, 'info');
    const data = await api('/api/system/dependencies/install', {
        method: 'POST',
        body: JSON.stringify({ name }),
    });
    if (data.success) {
        showToast(`${name} 安装成功`, 'success');
        checkDeps();
    } else {
        showToast(`安装失败: ${data.message}`, 'error');
        if (btnEl) {
            btnEl.disabled = false;
            btnEl.textContent = '安装';
        }
    }
}

// ==================== Marketplace ====================
function debounceSearch() {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => searchMarketplace(), 500);
}

async function searchMarketplace() {
    const keyword = document.getElementById('searchKeyword').value.trim();
    const category = document.getElementById('categoryFilter').value;
    const grid = document.getElementById('marketplaceGrid');

    const isInitialLoad = !keyword && !category && state.searchPage === 1;
    const loadingMsg = isInitialLoad
        ? '正在从 Dify Marketplace 获取插件列表（首次加载可能需要几秒钟）...'
        : '正在搜索...';

    grid.innerHTML = `
        <div class="empty-state">
            <div class="loading-spinner"></div>
            <p>${loadingMsg}</p>
        </div>
    `;

    const data = await api(`/api/marketplace/search?keyword=${encodeURIComponent(keyword)}&category=${category}&page=${state.searchPage}&page_size=${state.searchPageSize}`);

    if (!data.success) {
        grid.innerHTML = `
            <div class="empty-state">
                <p>❌ ${data.message}</p>
                <p class="sub">请检查网络连接是否正常，工具需要能访问 marketplace.dify.ai</p>
                <button class="btn btn-outline" style="margin-top:12px;" onclick="searchMarketplace()">重试</button>
            </div>`;
        return;
    }

    const plugins = data.data.plugins || [];
    state.searchTotal = data.data.total || 0;

    if (plugins.length === 0) {
        grid.innerHTML = `
            <div class="empty-state">
                <p>未找到匹配的插件</p>
                <p class="sub">尝试使用不同的关键词搜索</p>
            </div>
        `;
        document.getElementById('marketPagination').style.display = 'none';
        return;
    }

    grid.innerHTML = plugins.map(plugin => {
        const label = plugin.label?.en_US || plugin.label?.zh_Hans || plugin.name || '';
        const desc = plugin.description?.en_US || plugin.description?.zh_Hans || '';
        const author = plugin.author || '';
        const version = plugin.latest_version || '';
        const category = plugin.category || '';
        const identifier = plugin.plugin_unique_identifier || plugin.unique_identifier || '';

        return `
            <div class="plugin-card" onclick="showPluginDetail('${encodeURIComponent(JSON.stringify(plugin))}')">
                <div class="plugin-card-header">
                    <div class="plugin-icon">
                        ${plugin.icon ? `<img src="${plugin.icon}" onerror="this.parentElement.innerHTML='<span class=\\'plugin-icon-placeholder\\'>${label.charAt(0).toUpperCase()}</span>'">` : `<span class="plugin-icon-placeholder">${label.charAt(0).toUpperCase()}</span>`}
                    </div>
                    <div class="plugin-card-info">
                        <div class="plugin-card-name" title="${label}">${label}</div>
                        <div class="plugin-card-author">${author}</div>
                    </div>
                </div>
                <div class="plugin-card-desc">${desc || '暂无描述'}</div>
                <div class="plugin-card-meta">
                    <div class="plugin-card-tags">
                        <span class="tag tag-version">v${version}</span>
                        ${category ? `<span class="tag tag-category">${category}</span>` : ''}
                    </div>
                    <div class="plugin-card-actions">
                        <button class="btn-icon" title="下载" onclick="event.stopPropagation(); downloadPlugin('${author}', '${plugin.name}', '${version}', '${encodeURIComponent(plugin.latest_package_url || '')}')">
                            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
                        </button>
                    </div>
                </div>
            </div>
        `;
    }).join('');

    // Pagination
    const totalPages = Math.ceil(state.searchTotal / state.searchPageSize);
    if (totalPages > 1) {
        document.getElementById('marketPagination').style.display = 'flex';
        document.getElementById('pageInfo').textContent = `第 ${state.searchPage} / ${totalPages} 页 (共 ${state.searchTotal} 个)`;
    } else {
        document.getElementById('marketPagination').style.display = 'none';
    }
}

function prevPage() {
    if (state.searchPage > 1) {
        state.searchPage--;
        searchMarketplace();
    }
}

function nextPage() {
    const totalPages = Math.ceil(state.searchTotal / state.searchPageSize);
    if (state.searchPage < totalPages) {
        state.searchPage++;
        searchMarketplace();
    }
}

function showPluginDetail(pluginJson) {
    const plugin = JSON.parse(decodeURIComponent(pluginJson));
    const label = plugin.label?.en_US || plugin.label?.zh_Hans || plugin.name || '';
    const desc = plugin.description?.en_US || plugin.description?.zh_Hans || '';
    const author = plugin.author || '';
    const version = plugin.latest_version || '';
    const category = plugin.category || '';
    const rating = plugin.rating || 0;
    const installCount = plugin.install_count || 0;
    const pkgUrl = encodeURIComponent(plugin.latest_package_url || '');

    openModal(label, `
        <div style="margin-bottom:16px;">
            <div style="display:flex;align-items:center;gap:8px;margin-bottom:12px;">
                <span class="tag tag-version">v${version}</span>
                ${category ? `<span class="tag tag-category">${category}</span>` : ''}
                <span style="font-size:12px;color:var(--text-muted)">作者: ${author}</span>
            </div>
            <p style="font-size:13px;color:var(--text-secondary);line-height:1.6;margin-bottom:16px;">${desc || '暂无描述'}</p>
            <div style="display:flex;gap:16px;font-size:12px;color:var(--text-muted);margin-bottom:20px;">
                <span>⭐ ${rating}</span>
                <span>📥 ${installCount} 次安装</span>
            </div>
        </div>
        <div style="display:flex;gap:10px;">
            <button class="btn btn-primary" onclick="downloadPlugin('${author}', '${plugin.name}', '${version}', '${pkgUrl}'); closeModal();">
                下载插件
            </button>
            <button class="btn btn-outline" onclick="closeModal()">关闭</button>
        </div>
    `);
}

// ==================== Download Plugin ====================
async function downloadPlugin(author, name, version, encodedPackageUrl) {
    showToast(`正在下载 ${author}/${name}@${version}...`, 'info');

    const packageUrl = encodedPackageUrl ? decodeURIComponent(encodedPackageUrl) : '';
    const data = await api('/api/marketplace/download', {
        method: 'POST',
        body: JSON.stringify({ author, name, version, package_url: packageUrl }),
    });

    if (data.success) {
        showToast(`下载成功: ${data.data.filename}`, 'success');
        state.downloadedPlugins.push({
            filename: data.data.filename,
            path: data.data.file_path,
            size: data.data.size,
            name: name,
            author: author,
            version: version,
        });
        refreshDownloadedFiles();
    } else {
        showToast(`下载失败: ${data.message}`, 'error');
    }
}

function refreshDownloadedFiles() {
    const container = document.getElementById('downloadedFiles');
    if (state.downloadedPlugins.length === 0) {
        container.innerHTML = `
            <div class="empty-state small">
                <p>暂无已下载的插件</p>
                <p class="sub">请先从插件市场下载插件</p>
            </div>
        `;
        return;
    }

    container.innerHTML = state.downloadedPlugins.map((p, i) => `
        <div class="file-item ${state.selectedForPackage.includes(p.path) ? 'selected' : ''}"
             onclick="toggleFileSelection(${i}, 'downloaded')">
            <div class="file-item-icon">📦</div>
            <div class="file-item-info">
                <div class="file-item-name">${p.filename}</div>
                <div class="file-item-size">${formatSize(p.size)}</div>
            </div>
            <input type="checkbox" class="file-item-check"
                   ${state.selectedForPackage.includes(p.path) ? 'checked' : ''}
                   onclick="event.stopPropagation(); toggleFileSelection(${i}, 'downloaded')">
        </div>
    `).join('');
}

// ==================== File Upload ====================
function handleDragOver(e) {
    e.preventDefault();
    e.currentTarget.classList.add('dragover');
}

function handleDragLeave(e) {
    e.currentTarget.classList.remove('dragover');
}

function handleDrop(e) {
    e.preventDefault();
    e.currentTarget.classList.remove('dragover');
    const files = e.dataTransfer.files;
    handleFileUpload(files);
}

async function handleFileUpload(files) {
    if (!files || files.length === 0) return;

    for (const file of files) {
        if (!file.name.endsWith('.difypkg')) {
            showToast(`${file.name} 不是 .difypkg 文件`, 'warning');
            continue;
        }

        const formData = new FormData();
        formData.append('file', file);

        try {
            const resp = await fetch('/api/upload', { method: 'POST', body: formData });
            const data = await resp.json();

            if (data.success) {
                state.localFiles.push(data.data);
                showToast(`上传成功: ${file.name}`, 'success');
            } else {
                showToast(`上传失败: ${data.message}`, 'error');
            }
        } catch (e) {
            showToast(`上传失败: ${e.message}`, 'error');
        }
    }

    renderLocalFiles();
}

function renderLocalFiles() {
    const container = document.getElementById('localFiles');
    if (state.localFiles.length === 0) {
        container.innerHTML = '';
        return;
    }

    container.innerHTML = state.localFiles.map((f, i) => `
        <div class="file-item ${state.selectedForPackage.includes(f.path) ? 'selected' : ''}"
             onclick="toggleFileSelection(${i}, 'local')">
            <div class="file-item-icon">📁</div>
            <div class="file-item-info">
                <div class="file-item-name">${f.filename}</div>
                <div class="file-item-size">${formatSize(f.size)}</div>
            </div>
            <input type="checkbox" class="file-item-check"
                   ${state.selectedForPackage.includes(f.path) ? 'checked' : ''}
                   onclick="event.stopPropagation(); toggleFileSelection(${i}, 'local')">
        </div>
    `).join('');
}

function switchSourceTab(tab) {
    document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
    document.getElementById('sourceDownloaded').classList.add('hidden');
    document.getElementById('sourceLocal').classList.add('hidden');

    if (tab === 'downloaded') {
        document.getElementById('sourceDownloaded').classList.remove('hidden');
        document.querySelectorAll('.tab-btn')[0].classList.add('active');
    } else {
        document.getElementById('sourceLocal').classList.remove('hidden');
        document.querySelectorAll('.tab-btn')[1].classList.add('active');
    }
}

function toggleFileSelection(index, source) {
    const list = source === 'downloaded' ? state.downloadedPlugins : state.localFiles;
    const path = list[index].path;

    const idx = state.selectedForPackage.indexOf(path);
    if (idx >= 0) {
        state.selectedForPackage.splice(idx, 1);
    } else {
        state.selectedForPackage.push(path);
    }

    if (source === 'downloaded') {
        refreshDownloadedFiles();
    } else {
        renderLocalFiles();
    }

    updateSelectedList();
}

function updateSelectedList() {
    const container = document.getElementById('selectedList');
    if (state.selectedForPackage.length === 0) {
        container.innerHTML = '<p class="empty-hint">请从左侧选择要打包的插件</p>';
        return;
    }

    const allFiles = [...state.downloadedPlugins, ...state.localFiles];
    container.innerHTML = state.selectedForPackage.map(path => {
        const file = allFiles.find(f => f.path === path);
        if (!file) return '';
        return `
            <div class="selected-item">
                <span class="selected-item-name">${file.filename}</span>
                <button class="selected-item-remove" onclick="removeFromSelected('${path}')">&times;</button>
            </div>
        `;
    }).join('');
}

function removeFromSelected(path) {
    const idx = state.selectedForPackage.indexOf(path);
    if (idx >= 0) state.selectedForPackage.splice(idx, 1);
    refreshDownloadedFiles();
    renderLocalFiles();
    updateSelectedList();
}

// ==================== Repackage ====================
async function startRepackage() {
    if (state.selectedForPackage.length === 0) {
        showToast('请先选择要打包的插件', 'warning');
        return;
    }

    const platform = document.getElementById('targetPlatform').value;
    const pipMirror = document.getElementById('pipMirror').value;
    const suffix = document.getElementById('outputSuffix').value || 'offline';

    const progressCard = document.getElementById('repackageProgress');
    const progressList = document.getElementById('progressList');
    progressCard.classList.remove('hidden');

    progressList.innerHTML = state.selectedForPackage.map((path, i) => {
        const allFiles = [...state.downloadedPlugins, ...state.localFiles];
        const file = allFiles.find(f => f.path === path);
        return `
            <div class="progress-item" id="progress-${i}">
                <div class="progress-item-icon pending" id="progress-icon-${i}">
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/></svg>
                </div>
                <div class="progress-item-info">
                    <div class="progress-item-name">${file ? file.filename : path}</div>
                    <div class="progress-item-status" id="progress-status-${i}">等待中...</div>
                </div>
            </div>
        `;
    }).join('');

    for (let i = 0; i < state.selectedForPackage.length; i++) {
        const path = state.selectedForPackage[i];

        // Update to running
        const icon = document.getElementById(`progress-icon-${i}`);
        const status = document.getElementById(`progress-status-${i}`);
        icon.className = 'progress-item-icon running';
        icon.innerHTML = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 12a9 9 0 1 1-6.219-8.56"/></svg>';
        status.textContent = '正在打包...';

        const data = await api('/api/plugin/repackage', {
            method: 'POST',
            body: JSON.stringify({ path, platform, pip_mirror: pipMirror, suffix }),
        });

        if (data.success) {
            icon.className = 'progress-item-icon success';
            icon.innerHTML = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="20 6 9 17 4 12"/></svg>';
            status.textContent = data.data.message || '打包完成';
            status.style.color = 'var(--accent-success)';
        } else {
            icon.className = 'progress-item-icon error';
            icon.innerHTML = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';
            status.textContent = data.message || '打包失败';
            status.style.color = 'var(--accent-danger)';
        }
    }

    showToast('所有插件打包完成！', 'success');
    refreshExports();
}

// ==================== Dify Connection ====================
function toggleLoginSection() {
    const form = document.getElementById('loginForm');
    const toggle = document.querySelector('.login-toggle');
    form.classList.toggle('hidden');
    toggle.classList.toggle('open');
}

function toggleTokenVisibility() {
    const input = document.getElementById('difyApiKey');
    input.type = input.type === 'password' ? 'text' : 'password';
}

async function loginAndGetToken() {
    const baseUrl = document.getElementById('difyBaseUrl').value.trim();
    const email = document.getElementById('difyEmail').value.trim();
    const password = document.getElementById('difyPassword').value.trim();
    const hint = document.getElementById('loginHint');
    const btn = document.getElementById('loginBtn');

    if (!baseUrl) {
        showToast('请先输入服务器地址', 'warning');
        return;
    }
    if (!email || !password) {
        showToast('请输入邮箱和密码', 'warning');
        return;
    }

    btn.disabled = true;
    btn.textContent = '登录中...';
    hint.textContent = '';

    const data = await api('/api/dify/login', {
        method: 'POST',
        body: JSON.stringify({ base_url: baseUrl, email, password }),
    });

    btn.disabled = false;
    btn.textContent = '登录';

    if (data.success) {
        // 登录成功，Session 和 CSRF Token 已在后端保存
        hint.innerHTML = '<span style="color:var(--accent-success)">✓ 登录成功，Cookie + CSRF Token 已保存，可以直接测试连接</span>';
        showToast('登录成功，现在可以测试连接和操作插件', 'success');
    } else {
        hint.innerHTML = `<span style="color:var(--accent-danger)">✕ ${data.message}</span>`;
        showToast(data.message, 'error');
    }
}

function updateAuthHint() {
    const authType = document.getElementById('authType').value;
    const loginSection = document.getElementById('loginSection');
    const apiKeyGroup = document.getElementById('apiKeyGroup');
    const daemonKeyGroup = document.getElementById('daemonKeyGroup');
    const daemonPortGroup = document.getElementById('daemonPortGroup');

    if (authType === 'console') {
        loginSection.style.display = '';
        apiKeyGroup.style.display = 'none';
        daemonKeyGroup.style.display = '';
        daemonPortGroup.style.display = '';
    } else {
        loginSection.style.display = 'none';
        apiKeyGroup.style.display = '';
        daemonKeyGroup.style.display = '';
        daemonPortGroup.style.display = '';
    }
}

async function testDifyConnection() {
    const baseUrl = document.getElementById('difyBaseUrl').value.trim();
    const apiKey = document.getElementById('difyApiKey').value.trim();
    const authType = document.getElementById('authType').value;

    if (!baseUrl) {
        showToast('请输入服务器地址', 'warning');
        return;
    }

    showToast('正在测试连接...', 'info');

    const data = await api('/api/dify/test', {
        method: 'POST',
        body: JSON.stringify({ base_url: baseUrl, api_key: apiKey, auth_type: authType }),
    });

    if (data.success) {
        state.connected = true;
        state.difyConfig = { base_url: baseUrl, api_key: apiKey, auth_type: authType };
        showToast('连接成功！', 'success');
        document.getElementById('connStatus').innerHTML = '<span class="status-dot online"></span>';
        document.getElementById('connStatus').title = '已连接';
    } else {
        state.connected = false;
        showToast(`连接失败: ${data.message}`, 'error');
        document.getElementById('connStatus').innerHTML = '<span class="status-dot offline"></span>';
        document.getElementById('connStatus').title = '连接失败';
    }
}

async function loadDifyPlugins() {
    if (!state.connected) {
        showToast('请先测试连接', 'warning');
        return;
    }

    const data = await api('/api/dify/plugins', {
        method: 'POST',
        body: JSON.stringify({
            ...state.difyConfig,
            page: 1,
            page_size: 100,
        }),
    });

    const tbody = document.getElementById('installedTableBody');

    if (!data.success) {
        tbody.innerHTML = `<tr><td colspan="4" class="empty-row">${data.message}</td></tr>`;
        return;
    }

    const plugins = data.data?.data?.plugins || data.data?.plugins || [];
    state.installedPlugins = plugins;

    if (plugins.length === 0) {
        tbody.innerHTML = '<tr><td colspan="4" class="empty-row">目标服务器暂无已安装插件</td></tr>';
        return;
    }

    tbody.innerHTML = plugins.map(p => {
        const name = p.name || p.plugin_unique_identifier || '-';
        const version = p.version || '-';
        const status = p.enabled !== false ? '运行中' : '已禁用';
        const statusClass = p.enabled !== false ? 'ok' : 'missing';
        const id = p.id || p.plugin_installation_id || '';

        return `
            <tr>
                <td>${name}</td>
                <td><span class="tag tag-version">${version}</span></td>
                <td><span class="dep-label ${statusClass}">${status}</span></td>
                <td>
                    <button class="btn btn-sm btn-danger" onclick="uninstallPlugin('${id}', '${name}')">卸载</button>
                </td>
            </tr>
        `;
    }).join('');
}

async function uninstallPlugin(id, name) {
    if (!confirm(`确定要卸载插件 "${name}" 吗？`)) return;

    const data = await api('/api/dify/uninstall', {
        method: 'POST',
        body: JSON.stringify({
            ...state.difyConfig,
            plugin_installation_id: id,
        }),
    });

    if (data.success) {
        showToast(`插件 ${name} 已卸载`, 'success');
        loadDifyPlugins();
    } else {
        showToast(`卸载失败: ${data.message}`, 'error');
    }
}

// ==================== Exports ====================
async function refreshExports() {
    const data = await api('/api/exports');
    state.exports = data || [];

    // Update export table in import page
    const tbody = document.getElementById('exportTableBody');
    if (state.exports.length === 0) {
        tbody.innerHTML = '<tr><td colspan="4" class="empty-row">暂无离线插件包</td></tr>';
    } else {
        tbody.innerHTML = state.exports.map(e => `
            <tr>
                <td><input type="checkbox" class="export-check" value="${e.path}" checked></td>
                <td>${e.filename}</td>
                <td>${formatSize(e.size)}</td>
                <td>
                    <button class="btn btn-sm btn-outline" onclick="window.open('/api/exports/download/${e.filename}')">下载</button>
                    <button class="btn btn-sm btn-danger" onclick="deleteExport('${e.filename}')">删除</button>
                </td>
            </tr>
        `).join('');
    }

    // Update manage table
    const manageTbody = document.getElementById('manageTableBody');
    if (state.exports.length === 0) {
        manageTbody.innerHTML = '<tr><td colspan="4" class="empty-row">暂无文件</td></tr>';
    } else {
        manageTbody.innerHTML = state.exports.map(e => `
            <tr>
                <td>${e.filename}</td>
                <td>${formatSize(e.size)}</td>
                <td>${new Date(e.modified * 1000).toLocaleString()}</td>
                <td>
                    <button class="btn btn-sm btn-outline" onclick="window.open('/api/exports/download/${e.filename}')">下载</button>
                    <button class="btn btn-sm btn-danger" onclick="deleteExport('${e.filename}')">删除</button>
                </td>
            </tr>
        `).join('');
    }
}

async function deleteExport(filename) {
    const data = await api('/api/exports/delete', {
        method: 'POST',
        body: JSON.stringify({ filename }),
    });

    if (data.success) {
        showToast('已删除', 'success');
        refreshExports();
    } else {
        showToast(data.message || '删除失败', 'error');
    }
}

function toggleSelectAll(checkbox) {
    document.querySelectorAll('.export-check').forEach(cb => {
        cb.checked = checkbox.checked;
    });
}

async function batchImportToDify() {
    if (!state.connected) {
        showToast('请先连接目标服务器', 'warning');
        return;
    }

    const selectedPaths = [];
    document.querySelectorAll('.export-check:checked').forEach(cb => {
        selectedPaths.push(cb.value);
    });

    if (selectedPaths.length === 0) {
        showToast('请选择要导入的插件', 'warning');
        return;
    }

    const daemonKey = document.getElementById('difyDaemonKey')?.value?.trim() || '';
    const daemonPort = parseInt(document.getElementById('difyDaemonPort')?.value) || 5002;

    showToast(`正在导入 ${selectedPaths.length} 个插件...`, 'info');

    let successCount = 0;
    let failCount = 0;

    for (const path of selectedPaths) {
        const data = await api('/api/dify/upload', {
            method: 'POST',
            body: JSON.stringify({
                ...state.difyConfig,
                pkg_path: path,
                verify_signature: false,
                daemon_key: daemonKey,
                daemon_port: daemonPort,
            }),
        });

        if (data.success) {
            successCount++;
            showToast(`✓ ${path.split('/').pop()} 导入成功`, 'success');
        } else {
            failCount++;
            showToast(`✕ ${path.split('/').pop()} 导入失败: ${data.message}`, 'error');
        }
    }

    showToast(`导入完成: ${successCount} 成功, ${failCount} 失败`, successCount > 0 ? 'success' : 'error');
    if (successCount > 0) loadDifyPlugins();
}

async function directUploadToDify(files) {
    if (!state.connected) {
        showToast('请先连接目标服务器', 'warning');
        return;
    }

    if (!files || files.length === 0) return;

    const baseUrl = document.getElementById('difyBaseUrl').value.trim();
    const apiKey = document.getElementById('difyApiKey').value.trim();
    const authType = document.getElementById('authType').value;
    const daemonKey = document.getElementById('difyDaemonKey')?.value?.trim() || '';
    const daemonPort = parseInt(document.getElementById('difyDaemonPort')?.value) || 5002;

    for (const file of files) {
        if (!file.name.endsWith('.difypkg')) {
            showToast(`${file.name} 不是 .difypkg 文件`, 'warning');
            continue;
        }

        showToast(`正在上传 ${file.name}...`, 'info');

        const formData = new FormData();
        formData.append('file', file);
        formData.append('base_url', baseUrl);
        formData.append('api_key', apiKey);
        formData.append('auth_type', authType);
        formData.append('verify_signature', 'false');
        formData.append('daemon_key', daemonKey);
        formData.append('daemon_port', daemonPort);

        try {
            const resp = await fetch('/api/dify/upload-local', { method: 'POST', body: formData });
            const data = await resp.json();

            if (data.success) {
                showToast(`${file.name} 上传成功`, 'success');
            } else {
                showToast(`${file.name} 上传失败: ${data.message}`, 'error');
            }
        } catch (e) {
            showToast(`上传失败: ${e.message}`, 'error');
        }
    }

    loadDifyPlugins();
}

// ==================== Utils ====================
function formatSize(bytes) {
    if (!bytes) return '0 B';
    const units = ['B', 'KB', 'MB', 'GB'];
    let i = 0;
    let size = bytes;
    while (size >= 1024 && i < units.length - 1) {
        size /= 1024;
        i++;
    }
    return `${size.toFixed(i > 0 ? 1 : 0)} ${units[i]}`;
}

async function loadProxyConfig() {
    const data = await api('/api/system/config');
    if (data) {
        document.getElementById('proxyInput').value = data.proxy || '';
        const statusEl = document.getElementById('proxyStatus');
        if (data.proxy) {
            statusEl.innerHTML = `<span style="color:var(--accent-success)">✓ 当前使用手动配置的代理: ${data.proxy}</span>`;
        } else {
            statusEl.innerHTML = `<span style="color:var(--text-muted)">未配置代理，直连网络</span>`;
        }
    }
}

async function saveProxy() {
    const proxy = document.getElementById('proxyInput').value.trim();
    const data = await api('/api/system/config', {
        method: 'POST',
        body: JSON.stringify({ proxy }),
    });
    if (data.success) {
        showToast('代理设置已保存', 'success');
        loadProxyConfig();
    } else {
        showToast('保存失败', 'error');
    }
}

async function openExportDir() {
    await api('/api/exports/open', { method: 'POST', body: JSON.stringify({ path: '' }) });
}
