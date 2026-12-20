const api = require('../../utils/api')
const session = require('../../utils/session')
const config = require('../../config')
const { formatRelativeTime } = require('../../utils/util')
const { normalizeComments } = require('../../utils/comments')
const imageCache = require('../../utils/image-cache')

const DEFAULT_COMMENT_PLACEHOLDER = '发表评论：'

function buildSingleImageSize(image) {
  if (!image) {
    return { width: 0, height: 0 }
  }
  const ratio = Math.max(Number(image.width) || 1, 1) /
    Math.max(Number(image.height) || 1, 1)
  if (ratio >= 1) {
    return {
      width: 500,
      height: Math.min(620, Math.max(260, Math.round(500 / ratio)))
    }
  }
  return {
    width: Math.min(500, Math.max(300, Math.round(620 * ratio))),
    height: 620
  }
}

function toNonNegativeCount(value, fallback = 0) {
  if (value === undefined || value === null || value === '') {
    return fallback
  }
  const count = Number(value)
  return Number.isFinite(count) && count >= 0
    ? Math.floor(count)
    : fallback
}

function normalizeLikes(rawLikes) {
  return (Array.isArray(rawLikes) ? rawLikes : []).map(like =>
    Object.assign({}, like, {
      nickname: like.nickname || '未知用户',
      avatarUrl: api.resolveAssetUrl(like.avatarUrl),
      isAi: Boolean(like.isAi)
    })
  )
}

Page({
  data: {
    pageTitle: '朋友圈详情',
    authStatus: 'checking',
    authError: '',
    currentUser: null,
    defaultAvatar: config.defaultAvatarPath,
    postId: 0,
    post: null,
    likes: [],
    isLoadingPost: false,
    postError: '',
    isNotFound: false,
    isDeleting: false,
    comments: [],
    commentsLoading: false,
    hasLoadedComments: false,
    commentsError: '',
    commentDraft: '',
    commentPlaceholder: DEFAULT_COMMENT_PLACEHOLDER,
    replyTarget: null,
    commentInputFocus: false,
    canSubmitComment: false,
    isSubmittingComment: false,
    maxCommentLength: config.maxCommentLength,
    showEmojiPicker: false,
    emojis: ['😊', '🥰', '😂', '👍', '✨', '🌙', '☁️', '🌷', '🍰', '❤️', '🎉', '😭'],
    showMoreMenu: false
  },

  onLoad(options) {
    const postId = Number(options && options.id)
    this._focusCommentFromRoute = Boolean(options && options.focus === 'comment')
    this._replyTargetCommentId = Number(options && options.replyTo) || 0
    this.setData({ postId })
    this.verifySession()
  },

  onShow() {
    if (
      this.data.authStatus === 'ready' &&
      this.data.postId &&
      !this.data.isDeleting
    ) {
      this.loadPage({ silent: true })
    }
  },

  async onPullDownRefresh() {
    try {
      if (this.data.authStatus === 'ready') {
        await this.loadPage({ silent: true })
      } else if (this.data.authStatus !== 'checking') {
        await this.verifySession()
      }
    } finally {
      wx.stopPullDownRefresh()
    }
  },

  async verifySession() {
    if (!this.data.postId) {
      this.setData({
        authStatus: 'error',
        authError: '帖子参数无效'
      })
      return
    }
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
        currentUser
      })
      await this.loadPage()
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

  async loadPage({ silent = false } = {}) {
    await Promise.all([
      this.loadPost({ silent }),
      this.loadComments({ silent })
    ])
    if (this.data.post && !this.data.postError && !this.data.isNotFound) {
      await this.markPostInteractionsRead()
      if (this._replyTargetCommentId) {
        const target = this.data.comments.find(
          comment =>
            Number(comment.id) === Number(this._replyTargetCommentId)
        )
        this._replyTargetCommentId = 0
        if (target) {
          this.applyReplyTarget(target)
          return
        }
      }
      if (this._focusCommentFromRoute) {
        this._focusCommentFromRoute = false
        this.setData({ commentInputFocus: true })
      }
    }
  },

  async loadPost({ silent = false } = {}) {
    const requestId = (this._postRequestId || 0) + 1
    this._postRequestId = requestId
    this.setData({
      isLoadingPost: !silent,
      postError: '',
      isNotFound: false
    })
    try {
      const post = await api.getPostDetail(this.data.postId)
      if (requestId !== this._postRequestId) {
        return
      }
      const images = (Array.isArray(post.images) ? post.images : []).map(
        (image, index) => {
          const displayUrl = api.resolveAssetUrl(image.url)
          const singleSize =
            (Array.isArray(post.images) ? post.images.length : 0) === 1
              ? buildSingleImageSize(image)
              : { width: 0, height: 0 }
          return Object.assign({}, image, {
            id: image.id || `${image.url || 'image'}-${index}`,
            displayUrl,
            singleWidth: singleSize.width,
            singleHeight: singleSize.height
          })
        }
      )
      const likes = normalizeLikes(post.likes)
      const authorAvatar = api.resolveAssetUrl(
        post.author && post.author.avatarUrl
      )
      const imageUrls = [authorAvatar]
      images.forEach(image => {
        imageUrls.push(image.displayUrl)
      })
      likes.forEach(like => {
        imageUrls.push(like.avatarUrl)
      })
      await imageCache.prefetchImageUrls(imageUrls)
      if (requestId !== this._postRequestId) {
        return
      }
      const localizedImages = images.map(image =>
        Object.assign({}, image, {
          displayUrl: imageCache.getPreferredImageUrl(image.displayUrl)
        })
      )
      const localizedLikes = likes.map(like =>
        Object.assign({}, like, {
          avatarUrl: imageCache.getPreferredImageUrl(like.avatarUrl)
        })
      )
      const likeCount = toNonNegativeCount(post.likeCount)
      const commentCount = toNonNegativeCount(post.commentCount)
      this.setData({
        likes: localizedLikes,
        post: Object.assign({}, post, {
          displayTime: formatRelativeTime(post.createdAt),
          likeCount,
          aiLikeCount: toNonNegativeCount(post.aiLikeCount, likeCount),
          commentCount,
          aiCommentCount: toNonNegativeCount(
            post.aiCommentCount,
            commentCount
          ),
          unreadCount: toNonNegativeCount(post.unreadCount),
          authorAvatar: imageCache.getPreferredImageUrl(authorAvatar),
          images: localizedImages,
          isOwner:
            this.data.currentUser &&
            this.data.currentUser.id === post.authorId
        })
      })
    } catch (error) {
      if (requestId !== this._postRequestId || error.isAuthError) {
        return
      }
      this.setData({
        likes: [],
        postError: api.getErrorMessage(error),
        isNotFound:
          error.statusCode === 404 || error.code === 'POST_NOT_FOUND'
      })
    } finally {
      if (requestId === this._postRequestId) {
        this.setData({ isLoadingPost: false })
      }
    }
  },

  async markPostInteractionsRead() {
    if (this._isMarkingInteractionsRead || !this.data.postId) {
      return
    }
    this._isMarkingInteractionsRead = true
    try {
      await api.markInteractionsRead({ postId: this.data.postId })
      if (this.data.post) {
        this.setData({ 'post.unreadCount': 0 })
      }
    } catch (error) {
      // 已读同步失败不阻断阅读；返回首页后会重新拉取未读数。
    } finally {
      this._isMarkingInteractionsRead = false
    }
  },

  async loadComments({ silent = false } = {}) {
    const requestId = (this._commentsRequestId || 0) + 1
    this._commentsRequestId = requestId
    this.setData({
      commentsLoading: !silent,
      commentsError: ''
    })
    try {
      const rawComments = await api.getComments(this.data.postId)
      if (requestId !== this._commentsRequestId) {
        return
      }
      const normalizedComments = normalizeComments(rawComments)
      await imageCache.prefetchImageUrls(
        normalizedComments.map(comment => comment.authorAvatar)
      )
      if (requestId !== this._commentsRequestId) {
        return
      }
      const comments = normalizedComments.map(comment =>
        Object.assign({}, comment, {
          authorAvatar: imageCache.getPreferredImageUrl(
            comment.authorAvatar
          )
        })
      )
      this.setData({
        comments,
        hasLoadedComments: true
      })
    } catch (error) {
      if (requestId !== this._commentsRequestId || error.isAuthError) {
        return
      }
      this.setData({
        commentsError: api.getErrorMessage(error)
      })
    } finally {
      if (requestId === this._commentsRequestId) {
        this.setData({ commentsLoading: false })
      }
    }
  },

  onRetryAuth() {
    this.verifySession()
  },

  onRetryPost() {
    this.loadPage()
  },

  onRetryComments() {
    this.loadComments()
  },

  onCommentInput(event) {
    const commentDraft = event.detail.value || ''
    this.setData({
      commentDraft,
      showEmojiPicker: false,
      canSubmitComment:
        !this.data.isSubmittingComment && Boolean(commentDraft.trim())
    })
  },

  onCommentFocus() {
    this.setData({
      commentInputFocus: true,
      showEmojiPicker: false,
      showMoreMenu: false
    })
  },

  onCommentBlur() {
    this.setData({ commentInputFocus: false })
  },

  onToggleEmojiPicker() {
    if (this.data.isSubmittingComment) {
      return
    }
    this.setData({
      showEmojiPicker: !this.data.showEmojiPicker,
      commentInputFocus: false,
      showMoreMenu: false
    })
  },

  onSelectEmoji(event) {
    if (this.data.isSubmittingComment) {
      return
    }
    const emoji = event.currentTarget.dataset.emoji || ''
    if (!emoji) {
      return
    }
    const nextDraft = Array.from(
      `${this.data.commentDraft || ''}${emoji}`
    )
    if (nextDraft.length > this.data.maxCommentLength) {
      wx.showToast({
        title: `评论不能超过 ${this.data.maxCommentLength} 个字符`,
        icon: 'none'
      })
      return
    }
    const commentDraft = nextDraft.join('')
    this.setData({
      commentDraft,
      canSubmitComment:
        !this.data.isSubmittingComment && Boolean(commentDraft.trim())
    })
  },

  onSelectReply(event) {
    const commentId = Number(event.currentTarget.dataset.id)
    const target = this.data.comments.find(
      comment => Number(comment.id) === commentId
    )
    if (!target) {
      return
    }
    this.applyReplyTarget(target)
  },

  applyReplyTarget(target) {
    const nickname = target.author.nickname || '未知用户'
    this.setData({
      replyTarget: {
        id: target.id,
        nickname,
        isAi: target.isAi
      },
      commentPlaceholder: `回复 ${nickname}：`,
      commentInputFocus: true,
      showEmojiPicker: false,
      showMoreMenu: false
    })
  },

  onCancelReply() {
    this.setData({
      replyTarget: null,
      commentPlaceholder: DEFAULT_COMMENT_PLACEHOLDER,
      commentInputFocus: false,
      showEmojiPicker: false
    })
  },

  async onSubmitComment() {
    if (this.data.isSubmittingComment) {
      return
    }

    const content = String(this.data.commentDraft || '').trim()
    if (!content) {
      wx.showToast({ title: '请输入评论内容', icon: 'none' })
      return
    }
    if (content.length > this.data.maxCommentLength) {
      wx.showToast({
        title: `评论不能超过 ${this.data.maxCommentLength} 个字符`,
        icon: 'none'
      })
      return
    }

    const replyTarget = this.data.replyTarget
    this.setData({
      isSubmittingComment: true,
      canSubmitComment: false
    })
    try {
      await api.addComment(
        this.data.postId,
        content,
        replyTarget ? replyTarget.id : null
      )
      this.setData({
        commentDraft: '',
        replyTarget: null,
        commentPlaceholder: DEFAULT_COMMENT_PLACEHOLDER,
        commentInputFocus: false,
        showEmojiPicker: false
      })
      await this.loadPage({ silent: true })

      if (replyTarget && replyTarget.isAi) {
        const aiEnabled =
          !this.data.currentUser ||
          this.data.currentUser.aiEnabled !== false
        wx.showToast({
          title: aiEnabled
            ? '伙伴可能会稍后回应'
            : '回复成功，虚拟伙伴互动已关闭',
          icon: 'none',
          duration: 2400
        })
      } else {
        wx.showToast({
          title: replyTarget ? '回复成功' : '评论成功',
          icon: 'success'
        })
      }
    } catch (error) {
      if (error.isAuthError) {
        return
      }
      wx.showToast({
        title: api.getErrorMessage(error),
        icon: 'none'
      })
    } finally {
      const draft = String(this.data.commentDraft || '')
      this.setData({
        isSubmittingComment: false,
        canSubmitComment: Boolean(draft.trim())
      })
    }
  },

  onPreviewImage(event) {
    const index = Number(event.currentTarget.dataset.index)
    if (!this.data.post || !Array.isArray(this.data.post.images)) {
      return
    }
    const urls = this.data.post.images.map(image => image.displayUrl)
    if (!Number.isInteger(index) || !urls[index]) {
      return
    }
    wx.previewImage({
      current: urls[index],
      urls
    })
  },

  onDeletePost() {
    if (this.data.isDeleting || this.data.isSubmittingComment) {
      return
    }
    const post = this.data.post
    if (!post || !post.isOwner) {
      return
    }

    wx.showModal({
      title: '删除这条朋友圈？',
      content: '删除后文字、图片和互动记录无法恢复。',
      confirmText: '删除',
      confirmColor: '#D9534F',
      cancelText: '取消',
      success: result => {
        if (result.confirm) {
          this.deletePost()
        }
      }
    })
  },

  async deletePost() {
    if (this.data.isDeleting) {
      return
    }

    this.setData({ isDeleting: true })
    try {
      await api.deletePost(this.data.postId)
      wx.showToast({ title: '删除成功', icon: 'success' })
      wx.reLaunch({ url: '/pages/feed/feed' })
    } catch (error) {
      if (error.isAuthError) {
        this.setData({ isDeleting: false })
        return
      }
      if (error.statusCode === 404 || error.code === 'POST_NOT_FOUND') {
        this.setData({
          isDeleting: false,
          post: null,
          postError: api.getErrorMessage(error),
          isNotFound: true
        })
        return
      }
      this.setData({ isDeleting: false })
      wx.showToast({
        title: api.getErrorMessage(error),
        icon: 'none'
      })
    }
  },

  onBackToFeed() {
    if (getCurrentPages().length > 1) {
      wx.navigateBack({ delta: 1 })
      return
    }
    wx.reLaunch({ url: '/pages/feed/feed' })
  },

  onToggleMoreMenu() {
    this.setData({
      showMoreMenu: !this.data.showMoreMenu,
      showEmojiPicker: false,
      commentInputFocus: false
    })
  },

  onCloseMoreMenu() {
    this.setData({ showMoreMenu: false })
  },

  async onRefreshFromMenu() {
    this.setData({ showMoreMenu: false })
    await this.loadPage({ silent: true })
  },

  onBackFromMenu() {
    this.setData({ showMoreMenu: false })
    this.onBackToFeed()
  },

  onImageError(event) {
    imageCache.logImageError('post-detail', event)
  }
})
