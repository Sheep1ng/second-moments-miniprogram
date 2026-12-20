const api = require('../../utils/api')
const session = require('../../utils/session')
const config = require('../../config')
const imageCache = require('../../utils/image-cache')

function padNumber(value) {
  return value < 10 ? `0${value}` : String(value)
}

function getStartOfDay(date) {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime()
}

function buildAlbumGroups(rawPosts, now = new Date()) {
  const todayStart = getStartOfDay(now)
  const yesterdayStart = todayStart - 24 * 60 * 60 * 1000
  const groups = []
  const groupMap = {}

  ;(Array.isArray(rawPosts) ? rawPosts : []).forEach(post => {
    const createdAt = Number(post.createdAt)
    const date = new Date(Number.isFinite(createdAt) ? createdAt : Date.now())
    const key = `${date.getFullYear()}-${padNumber(date.getMonth() + 1)}-${padNumber(date.getDate())}`
    let group = groupMap[key]
    if (!group) {
      const dayStart = getStartOfDay(date)
      let primary = String(date.getDate())
      let secondary = `${date.getMonth() + 1}月`
      if (dayStart === todayStart) {
        primary = '今天'
        secondary = ''
      } else if (dayStart === yesterdayStart) {
        primary = '昨天'
        secondary = ''
      } else if (date.getFullYear() !== now.getFullYear()) {
        secondary = `${date.getFullYear()}年${date.getMonth() + 1}月`
      }
      group = {
        key,
        primary,
        secondary,
        items: []
      }
      groupMap[key] = group
      groups.push(group)
    }

    group.items.push({
      id: post.id,
      content: post.content || '',
      displayTime: `${padNumber(date.getHours())}:${padNumber(date.getMinutes())}`,
      images: (Array.isArray(post.images) ? post.images : []).map(
        (image, index) => ({
          id: image.id || `${image.url || 'album-image'}-${index}`,
          displayUrl: api.resolveAssetUrl(image.url)
        })
      )
    })
  })

  return groups
}

Page({
  data: {
    pageTitle: '我的',
    authStatus: 'checking',
    authError: '',
    currentUser: null,
    avatarUrl: config.defaultAvatarPath,
    aiEnabled: true,
    aiStatusText: '已开启',
    isUpdatingAiEnabled: false,
    showNicknameEditor: false,
    nicknameDraft: '',
    nicknameLength: 0,
    maxNicknameLength: config.maxNicknameLength,
    nicknameError: '',
    isUpdatingNickname: false,
    isLoggingOut: false,
    postsLoading: false,
    hasLoadedAlbum: false,
    albumError: '',
    albumGroups: []
  },

  onLoad() {
    this.verifySession()
  },

  onShow() {
    if (this.data.authStatus === 'ready') {
      this.loadCurrentUser({ silent: true })
      this.loadAlbum({ silent: true })
    }
  },

  async verifySession() {
    if (!session.getToken()) {
      wx.showToast({ title: '请先登录', icon: 'none' })
      wx.reLaunch({ url: '/pages/login/login' })
      return
    }

    this.setData({
      authStatus: 'checking',
      authError: ''
    })
    await this.loadCurrentUser()
    if (this.data.authStatus === 'ready') {
      await this.loadAlbum()
    }
  },

  async loadCurrentUser({ silent = false } = {}) {
    if (silent && this.data.isUpdatingAiEnabled) {
      return
    }
    const requestId = (this._profileRequestId || 0) + 1
    this._profileRequestId = requestId
    if (!silent) {
      this.setData({
        authStatus: 'checking',
        authError: ''
      })
    }

    try {
      const currentUser = await api.getCurrentUser()
      if (requestId !== this._profileRequestId) {
        return
      }
      const avatarUrl = await imageCache.resolveImageUrl(
        api.resolveAssetUrl(currentUser && currentUser.avatarUrl)
      )
      if (requestId !== this._profileRequestId) {
        return
      }
      session.updateUserSummary(currentUser)
      const aiEnabled = currentUser.aiEnabled !== false
      this.setData({
        authStatus: 'ready',
        authError: '',
        currentUser,
        aiEnabled,
        aiStatusText: aiEnabled ? '已开启' : '已关闭',
        avatarUrl
      })
    } catch (error) {
      if (requestId !== this._profileRequestId || error.isAuthError) {
        return
      }
      if (!silent) {
        this.setData({
          authStatus: 'error',
          authError: api.getErrorMessage(error)
        })
      }
    }
  },

  onRetryAuth() {
    this.verifySession()
  },

  async loadAlbum({ silent = false } = {}) {
    if (this._isLoadingAlbum) {
      return
    }
    const requestId = (this._albumRequestId || 0) + 1
    this._albumRequestId = requestId
    this._isLoadingAlbum = true
    this.setData({
      postsLoading: !silent,
      albumError: ''
    })
    try {
      const timeline = await api.getTimeline()
      if (requestId !== this._albumRequestId) {
        return
      }
      const rawAlbumGroups = buildAlbumGroups(timeline)
      const imageUrls = []
      rawAlbumGroups.forEach(group => {
        group.items.forEach(entry => {
          entry.images.forEach(image => {
            imageUrls.push(image.displayUrl)
          })
        })
      })
      await imageCache.prefetchImageUrls(imageUrls)
      if (requestId !== this._albumRequestId) {
        return
      }
      const albumGroups = rawAlbumGroups.map(group =>
        Object.assign({}, group, {
          items: group.items.map(entry =>
            Object.assign({}, entry, {
              images: entry.images.map(image =>
                Object.assign({}, image, {
                  displayUrl: imageCache.getPreferredImageUrl(
                    image.displayUrl
                  )
                })
              )
            })
          )
        })
      )
      this.setData({
        albumGroups,
        hasLoadedAlbum: true
      })
    } catch (error) {
      if (requestId !== this._albumRequestId || error.isAuthError) {
        return
      }
      this.setData({
        albumError: api.getErrorMessage(error)
      })
    } finally {
      if (requestId === this._albumRequestId) {
        this._isLoadingAlbum = false
        this.setData({ postsLoading: false })
      }
    }
  },

  onRetryAlbum() {
    this.loadAlbum()
  },

  onOpenPost(event) {
    const postId = Number(event.currentTarget.dataset.id)
    if (!postId) {
      return
    }
    wx.navigateTo({ url: `/pages/post-detail/post-detail?id=${postId}` })
  },

  onOpenPublish() {
    wx.navigateTo({ url: '/pages/publish/publish' })
  },

  onOpenInteractionSettings() {
    wx.pageScrollTo({
      selector: '#interaction-settings',
      duration: 280
    })
  },

  onOpenFeed() {
    if (getCurrentPages().length > 1) {
      wx.navigateBack({ delta: 1 })
      return
    }
    wx.reLaunch({ url: '/pages/feed/feed' })
  },

  onAiEnabledChange(event) {
    if (this.data.isUpdatingAiEnabled || !this.data.currentUser) {
      this.setData({ aiEnabled: this.data.aiEnabled })
      return
    }
    const previousEnabled = this.data.aiEnabled
    const enabled = Boolean(event.detail.value)
    if (enabled === previousEnabled) {
      return
    }
    if (!enabled) {
      this.setData({ aiEnabled: false }, () => {
        this.setData({ aiEnabled: previousEnabled })
      })
      wx.showModal({
        title: '关闭虚拟伙伴互动？',
        content: '关闭后，新发布的朋友圈和回复不会收到伙伴的新回应，已有待回应任务将被取消；历史互动仍会保留。',
        confirmText: '关闭',
        confirmColor: '#D9534F',
        cancelText: '取消',
        success: result => {
          if (result.confirm) {
            this.updateAiSetting(false)
          }
        }
      })
      return
    }
    this.updateAiSetting(true)
  },

  async updateAiSetting(enabled) {
    const previousEnabled = this.data.aiEnabled
    this.setData({
      aiEnabled: enabled,
      aiStatusText: '保存中',
      isUpdatingAiEnabled: true
    })
    try {
      const updatedUser = await api.updateAiSettings(enabled)
      session.updateUserSummary(updatedUser)
      const updatedAiEnabled = updatedUser.aiEnabled !== false
      this.setData({
        currentUser: updatedUser,
        aiEnabled: updatedAiEnabled,
        aiStatusText: updatedAiEnabled ? '已开启' : '已关闭',
        isUpdatingAiEnabled: false
      })
      wx.showToast({
        title: updatedAiEnabled
          ? '已开启虚拟伙伴互动'
          : '已关闭，后续不会创建新互动',
        icon: 'none',
        duration: 2400
      })
    } catch (error) {
      if (error.isAuthError) {
        this.setData({
          aiEnabled: previousEnabled,
          isUpdatingAiEnabled: false,
          aiStatusText: previousEnabled ? '已开启' : '已关闭'
        })
        return
      }
      this.setData({
        aiEnabled: previousEnabled,
        aiStatusText: previousEnabled ? '已开启' : '已关闭',
        isUpdatingAiEnabled: false
      })
      wx.showToast({
        title: api.getErrorMessage(error),
        icon: 'none'
      })
    }
  },

  onOpenNicknameEditor() {
    if (!this.data.currentUser || this.data.isUpdatingNickname) {
      return
    }
    const nickname = this.data.currentUser.nickname || ''
    this.setData({
      showNicknameEditor: true,
      nicknameDraft: nickname,
      nicknameLength: Array.from(nickname).length,
      nicknameError: ''
    })
  },

  onCloseNicknameEditor() {
    if (this.data.isUpdatingNickname) {
      return
    }
    this.setData({
      showNicknameEditor: false,
      nicknameError: ''
    })
  },

  noop() {},

  onImageError(event) {
    imageCache.logImageError('profile', event)
  },

  onNicknameDraftInput(event) {
    const characters = Array.from(event.detail.value)
    const truncated = characters.length > config.maxNicknameLength
    const nicknameDraft = characters
      .slice(0, config.maxNicknameLength)
      .join('')

    this.setData({
      nicknameDraft,
      nicknameLength: Array.from(nicknameDraft).length,
      nicknameError: truncated
        ? `昵称不能超过 ${config.maxNicknameLength} 个字符`
        : ''
    })
  },

  async onSaveNickname() {
    if (this.data.isUpdatingNickname) {
      return
    }

    const nickname = this.data.nicknameDraft.trim()
    if (!nickname) {
      this.setData({ nicknameError: '请输入昵称' })
      wx.showToast({ title: '请输入昵称', icon: 'none' })
      return
    }
    if (Array.from(nickname).length > config.maxNicknameLength) {
      this.setData({
        nicknameError: `昵称不能超过 ${config.maxNicknameLength} 个字符`
      })
      return
    }
    if (
      this.data.currentUser &&
      nickname === this.data.currentUser.nickname
    ) {
      this.setData({
        showNicknameEditor: false,
        nicknameError: ''
      })
      return
    }

    this.setData({
      isUpdatingNickname: true,
      nicknameError: ''
    })
    try {
      const updatedUser = await api.updateNickname(nickname)
      session.updateUserSummary(updatedUser)
      this.setData({
        currentUser: updatedUser,
        avatarUrl: imageCache.getPreferredImageUrl(
          api.resolveAssetUrl(updatedUser && updatedUser.avatarUrl)
        ),
        showNicknameEditor: false,
        nicknameDraft: updatedUser.nickname || '',
        nicknameLength: Array.from(updatedUser.nickname || '').length,
        isUpdatingNickname: false,
        nicknameError: ''
      })
      wx.showToast({ title: '昵称已更新', icon: 'success' })
    } catch (error) {
      if (error.isAuthError) {
        this.setData({ isUpdatingNickname: false })
        return
      }
      this.setData({
        isUpdatingNickname: false,
        nicknameError: api.getErrorMessage(error)
      })
    }
  },

  onLogoutTap() {
    if (this.data.isLoggingOut) {
      return
    }
    wx.showModal({
      title: '退出登录',
      content: '退出后，需要重新输入手机号才能查看自己的朋友圈。',
      confirmText: '退出',
      success: result => {
        if (result.confirm) {
          this.logout()
        }
      }
    })
  },

  async logout() {
    if (this.data.isLoggingOut) {
      return
    }

    this.setData({ isLoggingOut: true })
    try {
      await api.logout()
    } catch (error) {
      if (!error.isAuthError) {
        this.setData({ isLoggingOut: false })
        wx.showToast({
          title: api.getErrorMessage(error),
          icon: 'none'
        })
        return
      }
    }

    session.clearSession()
    this.setData({ isLoggingOut: false })
    wx.reLaunch({ url: '/pages/login/login' })
  }
})
