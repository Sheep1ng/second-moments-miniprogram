const api = require('./api')
const { formatRelativeTime } = require('./util')

function normalizeComments(rawComments) {
  return (Array.isArray(rawComments) ? rawComments : [])
    .map(comment => {
      const author = comment.author || {}
      const replyToUser = comment.replyToUser || null
      const authorNickname = author.nickname || '未知用户'
      const replyToNickname = replyToUser
        ? replyToUser.nickname || '未知用户'
        : ''
      const isAi = comment.source === 'ai' || Boolean(author.isAi)
      const replyTargetIsAi = Boolean(replyToUser && replyToUser.isAi)

      return Object.assign({}, comment, {
        author: Object.assign({}, author, {
          nickname: authorNickname,
          isAi
        }),
        authorAvatar: api.resolveAssetUrl(author.avatarUrl),
        replyToUser: replyToUser
          ? Object.assign({}, replyToUser, {
              nickname: replyToNickname,
              isAi: replyTargetIsAi
            })
          : null,
        isAi,
        isReply: Boolean(comment.parentCommentId),
        replyTargetIsAi,
        displayTime: formatRelativeTime(comment.createdAt)
      })
    })
    .sort((left, right) => {
      const timeDiff = Number(left.createdAt) - Number(right.createdAt)
      return timeDiff || Number(left.id) - Number(right.id)
    })
}

function buildCommentThreads(rawComments) {
  const comments = normalizeComments(rawComments)
  const byId = {}
  comments.forEach(comment => {
    byId[Number(comment.id)] = comment
  })

  const threads = []
  const threadById = {}
  comments.forEach(comment => {
    const parent = byId[Number(comment.parentCommentId)]
    if (!comment.parentCommentId || !parent) {
      const thread = Object.assign({}, comment, { replies: [] })
      threadById[Number(comment.id)] = thread
      threads.push(thread)
    }
  })

  comments.forEach(comment => {
    if (!comment.parentCommentId || !byId[Number(comment.parentCommentId)]) {
      return
    }
    let root = byId[Number(comment.parentCommentId)]
    const visited = {}
    visited[Number(comment.id)] = true
    while (
      root &&
      root.parentCommentId &&
      byId[Number(root.parentCommentId)] &&
      !visited[Number(root.id)]
    ) {
      visited[Number(root.id)] = true
      root = byId[Number(root.parentCommentId)]
    }
    const thread = root ? threadById[Number(root.id)] : null
    if (thread) {
      thread.replies.push(comment)
    }
  })

  return threads
}

module.exports = {
  normalizeComments,
  buildCommentThreads
}
