// Both settings and the desktop pairing page use the running project's files.
export function bindExtensionSetup(panel, request) {
  panel.innerHTML = `
    <summary>安装 Chrome 扩展 <span>项目自带</span></summary>
    <div class="extension-steps">
      <section>
        <h3>1　打开 Chrome 扩展管理页</h3>
        <div class="extension-address">
          <code id="chrome-address">chrome://extensions/</code>
          <button type="button" class="button" data-copy="chrome-address">复制地址</button>
        </div>
        <p>在 Chrome 地址栏粘贴并回车，开启右上角的「开发者模式」。</p>
        <p class="extension-state" role="status"></p>
      </section>
      <section>
        <h3>2　加载本项目的扩展 <span class="extension-version"></span></h3>
        <div class="extension-local" hidden>
          <code id="extension-directory" dir="ltr"></code>
          <div class="extension-actions">
            <button type="button" class="button primary" data-copy="extension-directory">复制目录路径</button>
            <button type="button" class="button" data-open-extension>打开目录</button>
          </div>
          <p>点「加载已解压的扩展程序」，粘贴目录路径并确认。无需单独下载。</p>
        </div>
        <p id="extension-state" class="extension-state" role="status">正在查找项目目录…</p>
      </section>
      <section>
        <h3>3　核对连接</h3>
        <p>回到这里查看连接状态。若未连接，确认扩展已启用后再重试。</p>
        <p>原地更新后，在 Chrome 重新加载扩展。移动项目后，重新选择目录。</p>
      </section>
      <footer>
        <a href="/guide.html#extension" target="_blank" rel="noopener">安装图解</a>
        <a href="/guide.html#extensionWork" target="_blank" rel="noopener">采集与接收端</a>
        <a href="/extension.zip" download>单独下载 ZIP</a>
      </footer>
    </div>`;
  const find = selector => panel.querySelector(selector);
  const state = find('#extension-state');
  const addressState = find('#chrome-address').closest('section').querySelector('.extension-state');
  let loading = false;
  panel.addEventListener('toggle', async () => {
    if (!panel.open || loading) return;
    loading = true;
    addressState.textContent = '';
    find('.extension-local').hidden = true;
    find('.extension-version').textContent = '';
    state.textContent = '正在查找项目目录…';
    try {
      const {directory, version} = await request({});
      find('.extension-version').textContent = 'v' + version;
      find('#extension-directory').textContent = directory;
      find('.extension-local').hidden = !directory;
      state.textContent = directory ? '' :
        '此版本使用临时目录。请用下方的「单独下载 ZIP」，解压到项目内的固定文件夹，再点「加载已解压的扩展程序」选择含 manifest.json 的目录。';
    } catch (error) {
      find('.extension-local').hidden = true;
      state.textContent = error.message;
    } finally {
      loading = false;
    }
  });
  find('[data-open-extension]').onclick = async event => {
    const button = event.currentTarget;
    button.disabled = true;
    addressState.textContent = '';
    try {
      await request({open:true});
      state.textContent = '已打开本项目的扩展目录。';
    } catch (error) {
      state.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  };
  for (const button of panel.querySelectorAll('[data-copy]')) {
    button.onclick = async () => {
      const source = find('#' + button.dataset.copy);
      const label = button.dataset.copy === 'chrome-address' ? '地址' : '目录路径';
      const feedback = button.closest('section').querySelector('.extension-state');
      if (feedback === state) addressState.textContent = '';
      else if (!find('.extension-local').hidden) state.textContent = '';
      try {
        await navigator.clipboard.writeText(source.textContent);
      } catch {
        // The embedded desktop browser can disable the asynchronous clipboard API.
        const selection = window.getSelection();
        selection.selectAllChildren(source);
        if (!document.execCommand('copy')) {
          feedback.textContent = '已选中' + label + '，请按 Ctrl+C 复制。';
          return;
        }
        selection.removeAllRanges();
      }
      feedback.textContent = label + '已复制。';
    };
  }
}
