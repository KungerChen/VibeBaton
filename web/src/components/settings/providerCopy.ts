/** The settings text that the setup step shows as well. It is apart from the rest so that only this much is in the first download. */
const en = {
  connected: 'Configured providers', available: 'Providers to set up', noneConnected: 'None yet. Set one up below.', keysFailed: 'Could not read the saved keys.', manage: 'Manage', setUp: 'Set up',
  custom: 'Custom provider', customHelp: 'Any OpenAI-compatible service, for the assistant only.', customFor: 'Assistant only', customMissing: 'Not set up',
  baseUrl: 'Endpoint URL', key: 'API key', keyKeep: 'Saved. Type to replace it.', headers: 'Request headers', headersHint: 'One per line, for example X-Org-Id: demo',
  models: 'Model IDs', modelsHint: 'Only needed when the service cannot list its models. One per line.', save: 'Save', remove: 'Remove', removeConfirm: 'Remove this provider and its key?', removed: 'Provider removed', saved: 'Provider saved', invalidUrl: 'Enter a full http or https address.',
  listed: '{count} models', cancel: 'Cancel',
};

const zh: typeof en = {
  connected: '已配置的供应商', available: '待配置的供应商', noneConnected: '暂无，可在下方配置。', keysFailed: '读取已保存的密钥失败。', manage: '管理', setUp: '配置',
  custom: '自定义供应商', customHelp: '兼容 OpenAI 接口的服务，仅供助手使用。', customFor: '仅供助手', customMissing: '未配置',
  baseUrl: '接口地址', key: 'API 密钥', keyKeep: '已保存，输入新密钥可替换', headers: '请求头', headersHint: '每行一条，如 X-Org-Id: demo',
  models: '模型 ID', modelsHint: '服务无法列出模型时填写，每行一个。', save: '保存', remove: '移除', removeConfirm: '移除该供应商及其密钥？', removed: '已移除供应商', saved: '已保存供应商', invalidUrl: '请输入完整的 http 或 https 地址。',
  listed: '{count} 个模型', cancel: '取消',
};

export const PROVIDER_COPY = { en, zh };
