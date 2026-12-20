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
      const rawPartIndex = Number(comment.partIndex)
      const partIndex =
        Number.isInteger(rawPartIndex) && rawPartIndex >= 0
          ? rawPartIndex
          : 0
      const groupId = comment.groupId ? String(comment.groupId) : ''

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
        groupId: groupId || null,
        partIndex,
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
  const rootGroups = {}
  comments.forEach(comment => {
    const parent = byId[Number(comment.parentCommentId)]
    if (!comment.parentCommentId || !parent) {
      const groupKey = comment.groupId
        ? `group:${comment.groupId}`
        : `comment:${comment.id}`
      if (!rootGroups[groupKey]) {
        rootGroups[groupKey] = []
      }
      rootGroups[groupKey].push(comment)
    }
  })

  Object.keys(rootGroups).forEach(groupKey => {
    const group = rootGroups[groupKey].sort((left, right) => {
      const partDiff = Number(left.partIndex) - Number(right.partIndex)
      return partDiff || Number(left.id) - Number(right.id)
    })
    const base = group[0]
    const thread = Object.assign({}, base, {
      parts: group.map(part => Object.assign({}, part)),
      replies: []
    })
    threads.push(thread)
    group.forEach(part => {
      threadById[Number(part.id)] = thread
    })
  })

  const replyGroups = {}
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
      const groupKey = `${
        thread.id
      }:${comment.groupId || `comment:${comment.id}`}`
      if (!replyGroups[groupKey]) {
        replyGroups[groupKey] = {
          thread,
          comments: []
        }
      }
      replyGroups[groupKey].comments.push(comment)
    }
  })

  Object.keys(replyGroups).forEach(groupKey => {
    const group = replyGroups[groupKey]
    const parts = group.comments
      .sort((left, right) => {
        const partDiff = Number(left.partIndex) - Number(right.partIndex)
        return partDiff || Number(left.id) - Number(right.id)
      })
      .map(part => Object.assign({}, part))
    const reply = Object.assign({}, parts[0], { parts })
    group.thread.replies.push(reply)
  })

  threads.forEach(thread => {
    thread.replies.sort((left, right) => {
      const timeDiff = Number(left.createdAt) - Number(right.createdAt)
      return timeDiff || Number(left.id) - Number(right.id)
    })
  })

  return threads
}

module.exports = {
  normalizeComments,
  buildCommentThreads
}
