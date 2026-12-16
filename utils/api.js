const config = require('../config')
const session = require('./session')

const normalizedBaseUrl = config.apiBaseUrl.replace(/\/+$/, '')
let redirectingToLogin = false

function buildUrl(path) {
  if (/^https?:\/\//i.test(path)) {
    return path
  }

  const normalizedPath = path.startsWith('/') ? path : `/${path}`
  return `${normalizedBaseUrl}${normalizedPath}`
}

function resolveAssetUrl(path) {
  if (!path) {
    return config.defaultAvatarPath
  }
  if (
    /^(https?:|wxfile:|data:)/i.test(path) ||
    path.startsWith('/assets/')
  ) {
    return path
  }
  return buildUrl(path)
}

function getCurrentRoute() {
  try {
    const pages = getCurrentPages()
    if (!pages.length) {
      return ''
    }
    return pages[pages.length - 1].route || ''
  } catch (error) {
    return ''
  }
}

function extractErrorMessage(data, statusCode) {
  if (data && data.detail) {
    if (typeof data.detail === 'string') {
      return data.detail
    }
    if (typeof data.detail.message === 'string') {
      return data.detail.message
    }
    if (Array.isArray(data.detail) && data.detail[0]) {
      return data.detail[0].msg || '提交内容不合法'
    }
  }
  if (data && typeof data.message === 'string') {
    return data.message
  }
  if (statusCode >= 500) {
    return '服务器暂时不可用，请稍后重试'
  }
  return `请求失败（${statusCode}）`
}

function extractErrorCode(data) {
  if (data && data.detail && typeof data.detail === 'object') {
    return data.detail.code || ''
  }
  return ''
}

function createApiError({
  message,
  statusCode = 0,
  code = '',
  data = null,
  isNetworkError = false
}) {
  const error = new Error(message)
  error.name = 'ApiError'
  error.statusCode = statusCode
  error.code = code
  error.data = data
  error.isNetworkError = isNetworkError
  error.isAuthError = statusCode === 401
  return error
}

function redirectToLogin() {
  if (redirectingToLogin || getCurrentRoute() === 'pages/login/login') {
    return
  }

  redirectingToLogin = true
  wx.showToast({
    title: '登录状态已失效，请重新登录',
    icon: 'none',
    duration: 1800
  })
  wx.reLaunch({
    url: '/pages/login/login',
    complete() {
      redirectingToLogin = false
    }
  })
}

function handleUnauthorized() {
  session.clearSession()
  redirectToLogin()
}

function request({
  path,
  method = 'GET',
  data,
  header = {},
  auth = true,
  redirectOnUnauthorized = true
}) {
  const requestHeader = Object.assign(
    { 'content-type': 'application/json' },
    header
  )
  const token = session.getToken()

  if (auth && !token) {
    if (redirectOnUnauthorized) {
      handleUnauthorized()
    }
    return Promise.reject(
      createApiError({
        statusCode: 401,
        code: 'UNAUTHORIZED',
        message: '请先登录'
      })
    )
  }
  if (auth) {
    requestHeader.Authorization = `Bearer ${token}`
  }

  return new Promise((resolve, reject) => {
    wx.request({
      url: buildUrl(path),
      method: method.toUpperCase(),
      data,
      header: requestHeader,
      timeout: config.requestTimeout,
      success(response) {
        const statusCode = response.statusCode
        if (statusCode >= 200 && statusCode < 300) {
          resolve(response.data)
          return
        }

        const error = createApiError({
          statusCode,
          code: extractErrorCode(response.data),
          message: extractErrorMessage(response.data, statusCode),
          data: response.data
        })
        if (statusCode === 401 && auth && redirectOnUnauthorized) {
          handleUnauthorized()
        }
        reject(error)
      },
      fail(error) {
        const reason = error && error.errMsg ? error.errMsg : ''
        const message = reason.includes('timeout')
          ? '请求超时，请确认后端正在运行'
          : '无法连接服务器，请检查网络和 API 地址'
        reject(
          createApiError({
            message,
            isNetworkError: true
          })
        )
      }
    })
  })
}

function login(phone) {
  return request({
    path: '/api/auth/login',
    method: 'POST',
    data: { phone },
    auth: false
  })
}

function register(registrationToken, nickname) {
  return request({
    path: '/api/auth/register',
    method: 'POST',
    data: {
      registrationToken,
      nickname
    },
    auth: false
  })
}

function logout() {
  return request({
    path: '/api/auth/logout',
    method: 'POST',
    redirectOnUnauthorized: false
  })
}

function getCurrentUser() {
  return request({
    path: '/api/auth/me'
  })
}

function updateNickname(nickname) {
  return request({
    path: '/api/users/me',
    method: 'PATCH',
    data: { nickname }
  })
}

function updateAiSettings(enabled) {
  return request({
    path: '/api/users/me/ai-settings',
    method: 'PATCH',
    data: { enabled: Boolean(enabled) }
  })
}

function getTimeline() {
  return request({
    path: '/api/me/timeline'
  })
}

function createPost({ content, images = [] }) {
  return request({
    path: '/api/me/posts',
    method: 'POST',
    data: {
      content,
      images: images.map(image => ({
        url: image.url,
        width: image.width,
        height: image.height
      }))
    }
  })
}

function parseUploadResponse(data) {
  if (typeof data !== 'string') {
    return data
  }
  try {
    return JSON.parse(data)
  } catch (error) {
    return null
  }
}

function uploadImage(tempFilePath) {
  const token = session.getToken()
  if (!token) {
    handleUnauthorized()
    return Promise.reject(
      createApiError({
        statusCode: 401,
        code: 'UNAUTHORIZED',
        message: '请先登录'
      })
    )
  }

  return new Promise((resolve, reject) => {
    wx.uploadFile({
      url: buildUrl('/api/uploads'),
      filePath: tempFilePath,
      name: 'file',
      header: {
        Authorization: `Bearer ${token}`
      },
      timeout: config.uploadTimeout,
      success(response) {
        const statusCode = response.statusCode
        const data = parseUploadResponse(response.data)
        if (
          statusCode >= 200 &&
          statusCode < 300 &&
          data &&
          typeof data.url === 'string' &&
          Number(data.width) > 0 &&
          Number(data.height) > 0
        ) {
          resolve({
            url: data.url,
            width: Number(data.width),
            height: Number(data.height)
          })
          return
        }

        const error = createApiError({
          statusCode,
          code: extractErrorCode(data),
          message:
            statusCode >= 200 && statusCode < 300
              ? '图片上传响应格式不正确'
              : extractErrorMessage(data, statusCode),
          data
        })
        if (statusCode === 401) {
          handleUnauthorized()
        }
        reject(error)
      },
      fail(error) {
        const reason = error && error.errMsg ? error.errMsg : ''
        const message = reason.includes('timeout')
          ? '图片上传超时，请检查网络后重试'
          : '图片上传失败，请检查网络和 API 地址'
        reject(
          createApiError({
            message,
            isNetworkError: true
          })
        )
      }
    })
  })
}

function getPostDetail(postId) {
  return request({
    path: `/api/me/posts/${postId}`
  })
}

function deletePost(postId) {
  return request({
    path: `/api/me/posts/${postId}`,
    method: 'DELETE'
  })
}

function getComments(postId) {
  return request({
    path: `/api/me/posts/${postId}/comments`
  })
}

function addComment(postId, content, parentCommentId = null) {
  return request({
    path: `/api/me/posts/${postId}/comments`,
    method: 'POST',
    data: {
      content,
      parentCommentId: parentCommentId || null
    }
  })
}

function getUnreadInteractionCount() {
  return request({
    path: '/api/me/interactions/unread-count'
  })
}

function getInteractions() {
  return request({
    path: '/api/me/interactions'
  })
}

function markInteractionsRead(options = {}) {
  const data = {}
  if (options.postId) {
    data.postId = options.postId
  }
  if (Array.isArray(options.notificationIds)) {
    data.notificationIds = options.notificationIds
  }
  return request({
    path: '/api/me/interactions/read',
    method: 'POST',
    data
  })
}

function getErrorMessage(error) {
  if (error && error.message) {
    return error.message
  }
  return '请求失败，请稍后重试'
}

module.exports = {
  buildUrl,
  resolveAssetUrl,
  request,
  login,
  register,
  logout,
  getCurrentUser,
  updateNickname,
  updateAiSettings,
  getTimeline,
  createPost,
  uploadImage,
  getPostDetail,
  deletePost,
  getComments,
  addComment,
  getUnreadInteractionCount,
  getInteractions,
  markInteractionsRead,
  getErrorMessage
}
