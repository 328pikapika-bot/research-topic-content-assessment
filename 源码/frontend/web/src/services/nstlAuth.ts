/**
 * Platform demo authentication.
 *
 * The compatibility filename is kept because older UI modules import it.
 * No NSTL login, iframe, token, or redirect is used by this implementation.
 */
export interface PlatformUser {
  userId: string
  username: string
}

export type NstlUserInfo = PlatformUser

const API_BASE = (import.meta.env.VITE_API_BASE_URL || '/api/service/nstl/ai/agent/content-assessment').replace(/\/$/, '')

class PlatformAuthManager {
  private modal: HTMLDivElement | null = null
  private user: PlatformUser | null = null
  private authGeneration = 0
  private statusPromise: Promise<boolean> | null = null
  private statusGeneration = -1
  private pendingMutation: Promise<void> = Promise.resolve()
  private logoutRequired = false

  private invalidateStatus() {
    this.authGeneration += 1
    this.statusPromise = null
  }

  private queueMutation<T>(operation: () => Promise<T>): Promise<T> {
    const result = this.pendingMutation.then(operation)
    this.pendingMutation = result.then(() => undefined, () => undefined)
    return result
  }

  login(username: string, password: string): Promise<boolean> {
    return this.startLogin('/v1/auth/mock/login', { username: username.trim(), password })
  }

  loginDemo(): Promise<boolean> {
    return this.startLogin('/v1/auth/mock/demo-login', {})
  }

  private startLogin(path: string, credentials: Record<string, string>): Promise<boolean> {
    this.invalidateStatus()
    const generation = this.authGeneration
    return this.queueMutation(async () => {
      if (generation !== this.authGeneration) return false
      try {
        const response = await fetch(API_BASE + path, {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(credentials),
        })
        if (!response.ok) return false
        const result = await response.json() as { user_id?: string; username?: string }
        if (generation !== this.authGeneration || !result.user_id || !result.username) return false
        this.user = { userId: result.user_id, username: result.username }
        this.logoutRequired = false
        this.hideLoginModal()
        window.dispatchEvent(new CustomEvent('authSuccess', { detail: { userInfo: this.user } }))
        return true
      } catch {
        return false
      }
    })
  }

  checkAuth(): Promise<boolean> {
    const generation = this.authGeneration
    if (this.statusPromise && this.statusGeneration === generation) return this.statusPromise
    const promise = this.queryStatus(generation)
    this.statusPromise = promise
    this.statusGeneration = generation
    void promise.finally(() => {
      if (this.statusPromise === promise) this.statusPromise = null
    })
    return promise
  }

  private async queryStatus(generation: number): Promise<boolean> {
    await this.pendingMutation
    if (generation !== this.authGeneration || this.logoutRequired) return Boolean(this.user)
    const previousUserId = this.user?.userId
    try {
      const response = await fetch(API_BASE + '/v1/auth/mock/status', {
        method: 'GET',
        credentials: 'same-origin',
        headers: { Accept: 'application/json' },
        cache: 'no-store',
      })
      if (!response.ok) throw new Error('登录状态查询失败')
      const result = await response.json() as { authenticated?: boolean; user?: PlatformUser | null }
      if (generation !== this.authGeneration || this.logoutRequired) return Boolean(this.user)
      this.user = result.authenticated && result.user?.userId ? result.user : null
      if (this.user && this.user.userId !== previousUserId) {
        window.dispatchEvent(new CustomEvent('authSuccess', { detail: { userInfo: this.user } }))
      } else if (!this.user && previousUserId) {
        window.dispatchEvent(new CustomEvent('authLogout'))
      }
      return Boolean(this.user)
    } catch {
      if (generation !== this.authGeneration || this.logoutRequired) return Boolean(this.user)
      this.user = null
      if (previousUserId) window.dispatchEvent(new CustomEvent('authLogout'))
      return false
    }
  }

  async requireUserScope(): Promise<string> {
    if (!(await this.checkAuth()) || !this.user) throw new Error('请先登录平台账号')
    return this.user.userId
  }

  async requirePlatformLogin(): Promise<string> {
    return this.requireUserScope()
  }

  getUserInfo(): PlatformUser | null { return this.user }
  isAuthenticated(): boolean { return Boolean(this.user) }
  // Compatibility hint for UI code only. The server derives identity from its verified session cookie.
  getUserScope(): string { return this.user?.userId || '' }
  isLocalFallbackEnabled(): boolean { return false }

  showLoginModal() {
    if (this.modal && document.body.contains(this.modal)) {
      this.modal.querySelector<HTMLInputElement>('input[name="platform-username"]')?.focus()
      return
    }

    const overlay = document.createElement('div')
    overlay.className = 'platform-login-overlay'
    const modal = document.createElement('div')
    modal.className = 'platform-login-modal'
    modal.setAttribute('role', 'dialog')
    modal.setAttribute('aria-modal', 'true')
    modal.setAttribute('aria-labelledby', 'platform-login-title')
    const closeButton = document.createElement('button')
    closeButton.className = 'platform-login-close'; closeButton.type = 'button'; closeButton.setAttribute('aria-label', '关闭'); closeButton.textContent = '×'
    const mark = document.createElement('div')
    mark.className = 'platform-login-mark'; mark.setAttribute('aria-hidden', 'true'); mark.textContent = '文'
    const title = document.createElement('h2')
    title.id = 'platform-login-title'; title.textContent = '登录科技文献智能服务平台'
    const subtitle = document.createElement('p')
    subtitle.className = 'platform-login-subtitle'; subtitle.textContent = '登录后使用智能体、上传材料和历史任务功能'
    const form = document.createElement('form')
    form.className = 'platform-login-form'
    const createField = (labelText: string, name: string, type = 'text', placeholder: string) => {
      const label = document.createElement('label'); label.textContent = labelText
      const input = document.createElement('input'); input.name = name; input.type = type; input.autocomplete = type === 'password' ? 'current-password' : 'username'; input.placeholder = placeholder
      label.appendChild(input); return label
    }
    const error = document.createElement('p'); error.className = 'platform-login-error'; error.setAttribute('role', 'alert')
    const submit = document.createElement('button'); submit.className = 'platform-login-submit'; submit.type = 'submit'; submit.textContent = '登录'
    const demo = document.createElement('div'); demo.className = 'platform-login-demo'; demo.hidden = true
    form.append(createField('账号', 'platform-username', 'text', '请输入账号'), createField('密码', 'platform-password', 'password', '请输入密码'), error, submit, demo)
    modal.append(closeButton, mark, title, subtitle, form)
    overlay.appendChild(modal)
    document.body.appendChild(overlay)
    this.modal = overlay

    const close = () => this.hideLoginModal()
    overlay.addEventListener('click', (event) => {
      if (event.target === overlay || (event.target as Element).closest('.platform-login-close')) close()
    })
    form.addEventListener('submit', async (event) => {
      event.preventDefault()
      const username = form.elements.namedItem('platform-username') as HTMLInputElement
      const password = form.elements.namedItem('platform-password') as HTMLInputElement
      const ok = await this.login(username.value, password.value)
      if (!ok && error) error.textContent = '账号或密码错误，或当前环境未启用模拟登录'
    })
    overlay.addEventListener('keydown', (event) => {
      if ((event as KeyboardEvent).key === 'Escape') close()
    })
    modal.querySelector<HTMLInputElement>('input[name="platform-username"]')?.focus()
    void this.loadDemoLogin(demo, overlay, error)
  }

  private async loadDemoLogin(container: HTMLDivElement, overlay: HTMLDivElement, error: HTMLParagraphElement) {
    try {
      const response = await fetch(API_BASE + '/v1/auth/mock/status', {
        credentials: 'same-origin', cache: 'no-store', headers: { Accept: 'application/json' },
      })
      if (!response.ok) return
      const result = await response.json() as { demo_login?: { username?: string; password?: string } }
      const username = result.demo_login?.username
      if (!username || this.modal !== overlay) return
      const account = document.createElement('p'); account.textContent = `测试体验账号：${username}`
      const password = document.createElement('p'); password.textContent = `体验密码：${result.demo_login?.password || ''}`
      const button = document.createElement('button'); button.type = 'button'; button.className = 'platform-login-demo-button'; button.textContent = '一键体验登录'
      const note = document.createElement('p'); note.className = 'platform-login-demo-note'; note.textContent = '可填写以上账号密码，或一键登录。此账号由测试人员共享，请勿上传敏感材料。'
      container.append(account, password, button, note); container.hidden = false
      button.addEventListener('click', async () => {
        button.disabled = true; button.textContent = '正在登录…'; error.textContent = ''
        const ok = await this.loginDemo()
        if (!ok) {
          error.textContent = '测试体验登录暂不可用，请稍后重试或使用账号密码登录'
          button.disabled = false; button.textContent = '一键体验登录'
        }
      })
    } catch {
      // A missing test shortcut must not interfere with normal account login.
    }
  }

  hideLoginModal() { this.modal?.remove(); this.modal = null }

  expireSession() {
    this.invalidateStatus()
    this.logoutRequired = true
    this.user = null
    this.hideLoginModal()
    window.dispatchEvent(new CustomEvent('authLogout'))
  }

  logout(): Promise<boolean> {
    this.invalidateStatus()
    this.logoutRequired = true
    this.user = null
    this.hideLoginModal()
    window.dispatchEvent(new CustomEvent('authLogout'))
    return this.queueMutation(async () => {
      try {
        const response = await fetch(API_BASE + '/v1/auth/mock/logout', {
          method: 'POST',
          credentials: 'same-origin',
        })
        if (!response.ok) return false
        this.logoutRequired = false
        return true
      } catch {
        return false
      }
    })
  }
}

let authManager: PlatformAuthManager | null = null
export function createAuthManager(_config: Record<string, unknown> = {}) { if (!authManager) authManager = new PlatformAuthManager(); return authManager }
export function getAuthManager() { return authManager ?? createAuthManager() }
export function getCurrentUser() { return getAuthManager().getUserInfo() }
export function getBusinessUserScope() { return getAuthManager().getUserScope() }
export async function requireUserScope() { return getAuthManager().requireUserScope() }
export async function requirePlatformLogin() { return getAuthManager().requirePlatformLogin() }
export function expireSession() { getAuthManager().expireSession() }
