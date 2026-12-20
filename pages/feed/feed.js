const api = require('../../utils/api')
const session = require('../../utils/session')
const config = require('../../config')
const { formatRelativeTime } = require('../../utils/util')
const { buildCommentThreads } = require('../../utils/comments')
const imageCache = require('../../utils/image-cache')

function toNonNegativeCount(value, fallback = 0) {
  if (value === undefined || value === null || value === '') {
    return fallback
  }
  const count = Number(value)
  return Number.isFinite(count) && count >= 0
    ? Math.floor(count)
    : fallback
}

function normalizeImages(rawImages) {
  return (Array.isArray(rawImages) ? rawImages : []).map((image, index) => {
    const width = Math.max(Number(image.width) || 1, 1)
    const height = Math.max(Number(image.height) || 1, 1)
    return {
      id: image.id || `${image.url || 'image'}-${index}`,
      url: image.url,
      displayUrl: api.resolveAssetUrl(image.url),
      width,
      height
    }
  })
}

function buildSingleImageSize(image) {
  if (!image) {
    return { width: 0, height: 0 }
  }
  const ratio = image.width / image.height
  if (ratio >= 1) {
    return {
      width: 500,
      height: Math.min(600, Math.max(260, Math.round(500 / ratio)))
    }
  }
  return {
    width: Math.min(500, Math.max(300, Math.round(600 * ratio))),
    height: 600
  }
}

function collectPostImageUrls(post) {
  const urls = [post.authorAvatar]
  post.images.forEach(image => {
    urls.push(image.displayUrl)
  })
  post.comments.forEach(thread => {
    urls.push(thread.authorAvatar)
    ;(thread.replies || []).forEach(reply => {
      urls.push(reply.authorAvatar)
    })
  })
  return urls
}

function localizePostImages(post) {
  return Object.assign({}, post, {
    authorAvatar: imageCache.getPreferredImageUrl(post.authorAvatar),
    images: post.images.map(image =>
      Object.assign({}, image, {
        displayUrl: imageCache.getPreferredImageUrl(image.displayUrl)
      })
    ),
    comments: post.comments.map(thread =>
      Object.assign({}, thread, {
        authorAvatar: imageCache.getPreferredImageUrl(thread.authorAvatar),
        replies: (thread.replies || []).map(reply =>
          Object.assign({}, reply, {
            authorAvatar: imageCache.getPreferredImageUrl(reply.authorAvatar)
          })
        )
      })
    )
  })
}

function getNavigationMetrics() {
  let windowInfo = {}
  let menuRect = null
  try {
    windowInfo = wx.getWindowInfo
      ? wx.getWindowInfo()
      : wx.getSystemInfoSync()
  } catch (error) {
    windowInfo = {}
  }
  try {
    menuRect = wx.getMenuButtonBoundingClientRect
      ? wx.getMenuButtonBoundingClientRect()
      : null
  } catch (error) {
    menuRect = null
  }

  const statusBarHeight = Number(windowInfo.statusBarHeight) || 20
  const windowWidth = Number(windowInfo.windowWidth) || 375
  const windowHeight = Number(windowInfo.windowHeight) || 812
  const hasMenuRect = menuRect && menuRect.left > 0 && menuRect.height > 0
  const menuTop = hasMenuRect
    ? menuRect.top
    : statusBarHeight + 6
  const menuHeight = hasMenuRect ? menuRect.height : 32
  const headerHeight = hasMenuRect
    ? menuRect.bottom + Math.max(menuRect.top - statusBarHeight, 0)
    : statusBarHeight + 44
  const cameraRight = hasMenuRect
    ? windowWidth - menuRect.left + 8
    : 16
  const coverHeight = Math.round(
    Math.min(360, Math.max(292, windowHeight * 0.39))
  )

  return {
    statusBarHeight,
    menuTop,
    menuHeight,
    headerHeight,
    cameraRight,
    coverHeight
  }
}

Page({
  data: {
    authStatus: 'checking',
    authError: '',
    currentUser: null,
    currentUserAvatar: config.defaultAvatarPath,
    posts: [],
    totalUnreadCount: 0,
    postsLoading: false,
    hasLoadedPosts: false,
    feedError: '',
    actionMenuPostId: 0,
    isHeaderFixed: false,
    statusBarHeight: 20,
    menuTop: 26,
    menuHeight: 32,
    headerHeight: 64,
    cameraRight: 104,
    coverHeight: 316
  },

  onLoad() {
    this.setData(getNavigationMetrics())
    this.verifySession()
  },

  onShow() {
    const sessionUser = session.getUserSummary()
    if (this.data.authStatus === 'ready' && sessionUser) {
      this.setData({
        currentUser: sessionUser,
        currentUserAvatar: imageCache.getPreferredImageUrl(
          api.resolveAssetUrl(sessionUser.avatarUrl)
        )
      })
    }
    if (this.data.authStatus === 'ready' && this.data.hasLoadedPosts) {
      this.loadPosts({ silent: true })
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
    try {
      const currentUser = await api.getCurrentUser()
      session.updateUserSummary(currentUser)
      const currentUserAvatar = await imageCache.resolveImageUrl(
        api.resolveAssetUrl(currentUser && currentUser.avatarUrl)
      )
      this.setData({
        authStatus: 'ready',
        currentUser,
        currentUserAvatar
      })
      await this.loadPosts()
    } catch (error) {
      if (error.isAuthError) {
        return
      }
      this.setData({
        authStatus: 'error',
        authError: api.getErrorMessage(error)
      })
    }
  },

  async loadPosts({ silent = false } = {}) {
    if (this._isLoadingPosts) {
      wx.stopPullDownRefresh()
      return
    }

    const requestId = (this._loadRequestId || 0) + 1
    this._loadRequestId = requestId
    this._isLoadingPosts = true
    this.setData({
      postsLoading: !silent,
      feedError: ''
    })

    try {
      const [posts, unreadResult] = await Promise.all([
        api.getTimeline(),
        api.getUnreadInteractionCount()
      ])
      if (requestId !== this._loadRequestId) {
        return
      }

      const normalizedPosts = (Array.isArray(posts) ? posts : []).map(post => {
        const images = normalizeImages(post.images)
        const singleImageSize =
          images.length === 1 ? buildSingleImageSize(images[0]) : null
        const likeCount = toNonNegativeCount(post.likeCount)
        const commentCount = toNonNegativeCount(post.commentCount)
        const commentThreads = buildCommentThreads(post.comments)
        const unreadCount = toNonNegativeCount(post.unreadCount)
        return Object.assign({}, post, {
          displayTime: formatRelativeTime(post.createdAt),
          likeCount,
          commentCount,
          unreadCount,
          images,
          singleImageWidth: singleImageSize ? singleImageSize.width : 0,
          singleImageHeight: singleImageSize ? singleImageSize.height : 0,
          likeLabel: likeCount > 0 ? `${likeCount} 位伙伴赞过` : '',
          comments: commentThreads,
          hasComments: commentThreads.length > 0 || commentCount > 0,
          hasInteractions:
            likeCount > 0 || commentThreads.length > 0 || commentCount > 0,
          authorAvatar: api.resolveAssetUrl(
            post.author && post.author.avatarUrl
          )
        })
      })
      await imageCache.prefetchImageUrls(
        normalizedPosts.reduce(
          (urls, post) => urls.concat(collectPostImageUrls(post)),
          []
        )
      )
      if (requestId !== this._loadRequestId) {
        return
      }
      const localizedPosts = normalizedPosts.map(localizePostImages)
      const responseUnreadCount = Number(
        unreadResult && unreadResult.unreadCount
      )
      const summedUnreadCount = localizedPosts.reduce(
        (total, post) => total + post.unreadCount,
        0
      )

      this.setData({
        posts: localizedPosts,
        totalUnreadCount:
          Number.isFinite(responseUnreadCount) && responseUnreadCount >= 0
            ? Math.floor(responseUnreadCount)
            : summedUnreadCount,
        hasLoadedPosts: true,
        actionMenuPostId: 0
      })
    } catch (error) {
      if (requestId !== this._loadRequestId || error.isAuthError) {
        return
      }
      this.setData({
        feedError: api.getErrorMessage(error)
      })
    } finally {
      if (requestId === this._loadRequestId) {
        this._isLoadingPosts = false
        this.setData({ postsLoading: false })
        wx.stopPullDownRefresh()
      }
    }
  },

  onPageScroll(event) {
    const scrollTop = Number(event.scrollTop) || 0
    const switchPoint = Math.max(
      120,
      this.data.coverHeight - this.data.headerHeight - 24
    )
    const isHeaderFixed = scrollTop > switchPoint
    if (isHeaderFixed !== this.data.isHeaderFixed) {
      this.setData({
        isHeaderFixed,
        actionMenuPostId: 0
      })
    }
  },

  onPullDownRefresh() {
    if (this.data.authStatus === 'ready') {
      this.loadPosts({ silent: true })
      return
    }
    wx.stopPullDownRefresh()
    this.verifySession()
  },

  onRetryAuth() {
    this.verifySession()
  },

  onRetryPosts() {
    this.loadPosts()
  },

  onOpenPublish() {
    this.setData({ actionMenuPostId: 0 })
    wx.navigateTo({ url: '/pages/publish/publish' })
  },

  onOpenPost(event) {
    const postId = Number(event.currentTarget.dataset.id)
    if (!postId) {
      return
    }
    this.setData({ actionMenuPostId: 0 })
    wx.navigateTo({ url: `/pages/post-detail/post-detail?id=${postId}` })
  },

  onOpenComments(event) {
    const postId = Number(event.currentTarget.dataset.id)
    const commentId = Number(event.currentTarget.dataset.commentId) || 0
    if (!postId) {
      return
    }
    this.setData({ actionMenuPostId: 0 })
    const replyQuery = commentId ? `&replyTo=${commentId}` : ''
    wx.navigateTo({
      url: `/pages/post-detail/post-detail?id=${postId}&focus=comment${replyQuery}`
    })
  },

  onToggleActionMenu(event) {
    const postId = Number(event.currentTarget.dataset.id)
    if (!postId) {
      return
    }
    this.setData({
      actionMenuPostId:
        this.data.actionMenuPostId === postId ? 0 : postId
    })
  },

  onCloseActionMenu() {
    this.setData({ actionMenuPostId: 0 })
  },

  onPreviewImage(event) {
    const postId = Number(event.currentTarget.dataset.postId)
    const index = Number(event.currentTarget.dataset.index)
    const post = this.data.posts.find(item => Number(item.id) === postId)
    if (!post || !Array.isArray(post.images)) {
      return
    }
    const urls = post.images.map(image => image.displayUrl)
    if (!Number.isInteger(index) || !urls[index]) {
      return
    }
    this.setData({ actionMenuPostId: 0 })
    wx.previewImage({
      current: urls[index],
      urls
    })
  },

  onOpenProfile() {
    this.setData({ actionMenuPostId: 0 })
    wx.navigateTo({ url: '/pages/profile/profile' })
  },

  onImageError(event) {
    imageCache.logImageError('feed', event)
  },

  noop() {}
})
