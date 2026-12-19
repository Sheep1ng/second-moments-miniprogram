const api = require('../../utils/api')
const session = require('../../utils/session')
const config = require('../../config')
const { formatRelativeTime } = require('../../utils/util')

function toNonNegativeCount(value, fallback = 0) {
  if (value === undefined || value === null || value === '') {
    return fallback
  }
  const count = Number(value)
  return Number.isFinite(count) && count >= 0
    ? Math.floor(count)
    : fallback
}

Page({
  data: {
    pageTitle: '第二朋友圈',
    authStatus: 'checking',
    authError: '',
    currentUser: null,
    currentUserAvatar: config.defaultAvatarPath,
    posts: [],
    totalUnreadCount: 0,
    postsLoading: false,
    hasLoadedPosts: false,
    feedError: ''
  },

  onLoad() {
    this.verifySession()
  },

  onShow() {
    const sessionUser = session.getUserSummary()
    if (this.data.authStatus === 'ready' && sessionUser) {
      this.setData({
        currentUser: sessionUser,
        currentUserAvatar: api.resolveAssetUrl(sessionUser.avatarUrl)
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
      this.setData({
        authStatus: 'ready',
        currentUser,
        currentUserAvatar: api.resolveAssetUrl(
          currentUser && currentUser.avatarUrl
        )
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
        const previewImage = post.images && post.images[0]
        const naturalPreviewHeight = previewImage
          ? Math.round(
              320 *
                (Number(previewImage.height) /
                  Math.max(Number(previewImage.width), 1))
            )
          : 0
        const likeCount = toNonNegativeCount(post.likeCount)
        const commentCount = toNonNegativeCount(post.commentCount)
        const aiLikeCount = toNonNegativeCount(
          post.aiLikeCount,
          likeCount
        )
        const aiCommentCount = toNonNegativeCount(
          post.aiCommentCount,
          commentCount
        )
        const unreadCount = toNonNegativeCount(post.unreadCount)
        return Object.assign({}, post, {
          displayTime: formatRelativeTime(post.createdAt),
          likeCount,
          commentCount,
          aiLikeCount,
          aiCommentCount,
          unreadCount,
          authorAvatar: api.resolveAssetUrl(
            post.author && post.author.avatarUrl
          ),
          previewImageUrl: previewImage
            ? api.resolveAssetUrl(previewImage.url)
            : '',
          previewImageHeight: previewImage
            ? Math.min(340, Math.max(170, naturalPreviewHeight))
            : 0
        })
      })
      const responseUnreadCount = Number(
        unreadResult && unreadResult.unreadCount
      )
      const summedUnreadCount = normalizedPosts.reduce(
        (total, post) => total + post.unreadCount,
        0
      )

      this.setData({
        posts: normalizedPosts,
        totalUnreadCount:
          Number.isFinite(responseUnreadCount) && responseUnreadCount >= 0
            ? Math.floor(responseUnreadCount)
            : summedUnreadCount,
        hasLoadedPosts: true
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
    wx.navigateTo({ url: '/pages/publish/publish' })
  },

  onOpenPost(event) {
    const postId = event.currentTarget.dataset.id
    if (!postId) {
      return
    }
    wx.navigateTo({ url: `/pages/post-detail/post-detail?id=${postId}` })
  },

  onOpenProfile() {
    wx.navigateTo({ url: '/pages/profile/profile' })
  }
})
