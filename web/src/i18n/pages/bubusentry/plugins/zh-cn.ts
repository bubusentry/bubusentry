export default {
	bubu: {
		plugins: {
			authModes: {
				token_header: {
					label: 'Token Header (X-BubuSentry-Token)',
					description: '通过请求头 X-BubuSentry-Token 或 Authorization: Bearer 校验共享密钥。',
				},
				token_query: {
					label: 'Token Query (?token=)',
					description: '通过查询参数 ?token= 校验共享密钥。',
				},
				hmac_sha256: {
					label: 'HMAC-SHA256 (X-BubuSentry-Signature)',
					description: '通过 X-BubuSentry-Signature 或 X-Hub-Signature-256 校验请求体 HMAC-SHA256 签名。',
				},
				none: {
					label: '无鉴权（仅限内网信任源）',
					description: '跳过请求鉴权，仅适用于隔离内网且受信任的推送源。',
				},
			},
			imProviders: {
				wecom: {
					label: '企业微信 UserID',
					shortLabel: '企业微信',
					placeholder: '请输入企业微信 UserID（留空表示解绑）',
				},
				feishu: {
					label: '飞书 OpenID / UserID',
					shortLabel: '飞书',
					placeholder: '如 ou_xxxxxxxx（留空表示解绑）',
				},
				dingtalk: {
					label: '钉钉 UserID',
					shortLabel: '钉钉',
					placeholder: '请输入钉钉 UserID（留空表示解绑）',
				},
			},
			integrations: {
				zabbix: {
					name: 'Zabbix 监控',
					category: '基础设施监控',
					description: '适配 Zabbix 5.x/6.x/7.x Webhook Media Type JSON 推送，支持问题与恢复事件、严重级别及 Tag 解析。',
				},
				prometheus: {
					name: 'Prometheus Alertmanager',
					category: '云原生监控',
					description: '适配 Alertmanager Webhook v4 协议，自动拆包 alerts 数组并合并 commonLabels / commonAnnotations。',
				},
				aliyun: {
					name: '阿里云云监控 1.0 (CMS)',
					category: '云厂商监控',
					description: '适配阿里云云监控 1.0 多维度指标报警（表单 / JSON，推荐 Token Query 鉴权）及系统事件订阅。',
				},
				aliyun_sls: {
					name: '阿里云日志服务 (SLS)',
					category: '云厂商监控',
					description: '适配阿里云 SLS 日志告警自定义 Webhook（支持内置模板与原始 JSON，自动映射严重级别并去重，推荐 Token Header 鉴权）。',
				},
				aliyun_arms: {
					name: '阿里云 ARMS（应用监控）',
					category: '云厂商监控',
					description: '适配阿里云 ARMS 应用监控与托管 Prometheus 告警回调，自动提取标准标签，推荐 Token Header 鉴权。',
				},
				aliyun_cms2: {
					name: '阿里云云监控 2.0（统一告警中心）',
					category: '云厂商监控',
					description: '适配阿里云云监控 2.0（融合 CMS / SLS / ARMS，API 2024-03-30）Webhook 推送，支持事件聚合与自定义模板。',
				},
				tencent: {
					name: '腾讯云云监控',
					category: '公有云监控',
					description: '适配腾讯云监控 Webhook 回调，自动提取告警对象、策略信息、维度标签与恢复状态。',
				},
				webhook: {
					name: '通用 Webhook',
					category: '通用协议',
					description: '适配任意自定义 JSON 监控或日志平台（Splunk、ELK、SkyWalking 等），支持单条与批量事件拆包。',
				},
			},
			notifications: {
				wecom_bot: {
					name: '企业微信群机器人（Webhook）',
					badge: '群 Webhook',
					description: '企业微信群自定义机器人 Webhook 推送（单向 Markdown）。',
					fields: {
						webhook_url: {
							label: '企微群机器人 Webhook URL',
							placeholder: 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=...',
						},
					},
				},
				wecom_aibot: {
					name: '企业微信智能机器人（长连接）',
					badge: '长连接双向交互',
					description: '基于企微 WebSocket 长连接模式，无需公网 IP 与加解密，支持主动推告警、自动发现群 ChatID 及交互卡片认领/解决。',
					fields: {
						bot_id: {
							label: '机器人 BotID',
							placeholder: '企微管理后台 -> 智能机器人 -> API 长连接模式复制',
						},
						secret: {
							label: '长连接密钥 Secret',
							placeholder: '长连接专用 Secret（留空保持不变）',
						},
						chat_type: {
							label: '推送会话类型',
							options: {
								'2': '群聊 (chat_type = 2)',
								'1': '单聊 (chat_type = 1)',
							},
						},
						chatid: {
							label: '目标会话 ChatID / UserID',
							placeholder: '群聊填发现的 chatid；单聊填成员 userid（留空尝试取值班人）',
							help: '企微要求先在群聊提及机器人或私聊发送一条消息后才允许主动推送。运行长连接网关后可自动发现并选择。',
						},
						msg_mode: {
							label: '告警消息样式',
							options: {
								markdown: 'Markdown 富文本（兼容所有会话）',
								template_card: '模板交互卡片（支持认领/解决按钮回写）',
							},
						},
						ws_url: {
							label: 'WebSocket 接入地址',
							placeholder: 'wss://openws.work.weixin.qq.com',
							help: '公有云保持默认地址，私有化部署可替换为内部网关地址。',
						},
						auto_reply_bind: {
							label: '收到提及消息时自动回复会话 ChatID（便于快速绑定）',
						},
					},
				},
				feishu_ws: {
					name: '飞书长连接机器人（WebSocket 双向卡片）',
					badge: 'WebSocket 长连接',
					description: '基于飞书企业自建应用长连接（免公网回调域名），支持自动建群、双向交互卡片认领/解决与作战室指令。',
					fields: {
						app_id: {
							label: '飞书 App ID',
							placeholder: 'cli_xxxxxxxx',
						},
						app_secret: {
							label: '飞书 App Secret',
						},
						chat_id: {
							label: '默认通知群 chat_id',
							placeholder: 'oc_xxxxxxxxxxxxxxxx',
						},
						receive_id_type: {
							label: '接收 ID 类型',
							options: {
								chat_id: '群聊 (chat_id)',
								open_id: '个人 OpenID (open_id)',
								user_id: '个人 UserID (user_id)',
							},
						},
						api_base: {
							label: 'API 基地址（国际版 Lark 可改）',
							placeholder: 'https://open.feishu.cn',
						},
						capture_emoji_types: {
							label: '收录时间线触发表情（可选）',
							placeholder: 'PIN,OK',
							helpText: '在作战群对关键消息添加对应飞书表情（默认 PIN）即可一键收录进故障时间线，逗号分隔多个表情类型。',
						},
					},
				},
				dingtalk_stream: {
					name: '钉钉 Stream 长连接机器人（双向卡片）',
					badge: 'Stream 长连接',
					description: '基于钉钉 Stream 长连接协议（免公网域名），支持群聊/单聊动作卡片、双向互动卡片认领/解决与作战室指令。',
					fields: {
						client_id: {
							label: 'AppKey / Client ID',
						},
						client_secret: {
							label: 'AppSecret / Client Secret',
						},
						robot_code: {
							label: 'RobotCode（留空默认同 Client ID）',
						},
						open_conversation_id: {
							label: '目标群 openConversationId',
							placeholder: 'cidxxxxxxxx',
						},
						card_template_id: {
							label: '互动卡片模板 ID',
							placeholder: '钉钉卡片平台发布后的 cardTemplateId',
							help: '配置后通过 Stream 长连接推送双向互动卡片并回写故障状态；留空则使用 ActionCard 动作卡片。',
						},
						scene_group_template_id: {
							label: '场景群模板 ID（可选）',
							placeholder: '钉钉开放平台场景群 template_id',
							help: '配置后自动拉起钉钉专属场景群作战室并支持动态补拉成员、结案改名与归档解散；留空则保留站内作战室或绑定已有群。',
						},
						api_base: {
							label: 'API 基地址',
						},
					},
				},
				slack_app: {
					name: 'Slack 双向协同应用（Block Kit + Socket/HTTP）',
					badge: 'Block Kit + Socket/HTTP',
					callbackLabel: 'Slack 回调 URL',
					description: '原生 Slack App 插件，支持 Block Kit 富交互卡片原地刷新、专属作战频道自动创建/补拉/改名/归档、表情收录及 Socket Mode / HTTP 双模回调。',
					fields: {
						bot_token: {
							label: 'Bot User OAuth Token',
							placeholder: 'xoxb-xxxxxxxxxxxx',
						},
						app_token: {
							label: 'App-Level Token（Socket Mode 可选）',
							placeholder: 'xapp-1-xxxxxxxxxxxx',
							help: '配置后由 run_im_gateway 自动建立 Slack Socket Mode 长连接（免公网域名）。',
						},
						signing_secret: {
							label: 'Signing Secret（HTTP 回调验签可选）',
						},
						channel_id: {
							label: '默认通知频道 Channel ID（可选）',
							placeholder: 'C0123456789',
							help: '留空时单聊将自动按值班人绑定的 Slack User ID 经 conversations.open 发起私聊推送。',
						},
						warroom_is_private: {
							label: '自动创建的作战频道设为私有频道',
						},
						capture_emoji_types: {
							label: '收录时间线触发表情（可选）',
							placeholder: 'pushpin,memo',
							help: '在作战频道对关键消息添加对应 Slack 表情（默认 pushpin）即可收录进故障时间线，逗号分隔，置空停用。',
						},
						api_base: {
							label: 'Slack API 基地址',
							placeholder: 'https://slack.com/api',
						},
					},
				},
				wecom_app: {
					name: '企业微信自建应用（个人与交互卡片）',
					badge: '应用与回调',
					callbackLabel: '企微回调 URL',
					description: '通过企微自建应用 API 推送交互卡片及专属作战群消息，支持自动建群与公网回调认领/解决。',
					fields: {
						corp_id: {
							label: 'CorpID',
						},
						agent_id: {
							label: 'AgentID',
						},
						corp_secret: {
							label: 'CorpSecret',
						},
						token: {
							label: '回调校验 Token',
						},
						encoding_aes_key: {
							label: '回调 EncodingAESKey（43 位）',
						},
						default_touser: {
							label: '默认接收人（无值班人时指定）',
							placeholder: 'user1|user2',
						},
					},
				},
				dingtalk: {
					name: '钉钉群机器人（Webhook）',
					badge: '群 Webhook',
					description: '钉钉群自定义机器人 Markdown 推送与加签校验。',
					fields: {
						webhook_url: {
							label: '机器人 Webhook URL',
						},
						secret: {
							label: '加签密钥 Secret',
						},
					},
				},
				feishu: {
					name: '飞书群机器人（Webhook）',
					badge: '群 Webhook',
					description: '飞书群自定义机器人交互卡片推送与加签校验。',
					fields: {
						webhook_url: {
							label: '机器人 Webhook URL',
						},
						secret: {
							label: '加签密钥 Secret',
						},
					},
				},
				email: {
					name: 'SMTP 邮件通知',
					badge: 'SMTP 邮件',
					description: '标准 SMTP/SSL/TLS 邮件发送，支持个人邮箱与默认收件人列表。',
					fields: {
						smtp_host: {
							label: 'SMTP Host',
							placeholder: 'smtp.example.com',
						},
						smtp_port: {
							label: 'SMTP 端口',
						},
						smtp_user: {
							label: 'SMTP 账号',
						},
						smtp_password: {
							label: 'SMTP 密码 / 授权码',
						},
						default_recipients: {
							label: '默认收件人（逗号分隔）',
							placeholder: 'oncall1.example,oncall2.example',
						},
					},
				},
				webhook: {
					name: '自定义 Outbound Webhook',
					badge: '通用协议',
					description: '通用 HTTP Webhook 回调，支持自定义请求方法、Authorization Header 与 Jinja2 模板。',
					fields: {
						webhook_url: {
							label: 'Webhook 目标 URL',
						},
						authorization: {
							label: 'Authorization Header',
							placeholder: 'Bearer ...',
						},
					},
				},
				sms: {
					name: '短信强叫醒（阿里云 / 腾讯云 / HTTP）',
					badge: '短信强叫醒',
					description: '支持阿里云 SMS、腾讯云 SMS 及企业自建 HTTP 短信网关，同时支持作为手机号验证码登录通道复用。',
					fields: {
						provider: {
							label: '短信服务商',
							options: {
								generic_http: '通用企业 HTTP 短信网关',
								aliyun: '阿里云短信 (Dysmsapi)',
								tencent: '腾讯云短信 (SMS)',
							},
						},
						endpoint: {
							label: '网关 URL / Endpoint',
							placeholder: '留空使用云厂商默认地址',
						},
						access_key_id: {
							label: 'AccessKeyId / SecretId',
						},
						access_key_secret: {
							label: 'AccessKeySecret / Token',
						},
						sign_name: {
							label: '短信签名 (SignName)',
						},
						template_code: {
							label: '模板编码 / ID',
						},
						sdk_app_id: {
							label: '腾讯云 SdkAppId',
						},
						fallback_mobiles: {
							label: '备用手机号（逗号分隔）',
							placeholder: '13800138000,13900139000',
						},
					},
				},
				voice_call: {
					name: '语音电话外呼（阿里云 / 腾讯云 / HTTP）',
					badge: '语音电话强叫醒',
					callbackLabel: 'DTMF 回调 URL',
					description: 'P0/P1 强叫醒 TTS 语音外呼，支持按键 1 认领故障、按键 2 标记解决（DTMF 回调闭环）。',
					fields: {
						provider: {
							label: '语音外呼服务商',
							options: {
								generic_http: '通用企业 HTTP 语音网关',
								aliyun: '阿里云语音服务 (Dyvmsapi)',
								tencent: '腾讯云语音消息 (VMS)',
							},
						},
						endpoint: {
							label: '网关 URL / Endpoint',
							placeholder: '留空使用云厂商默认地址',
						},
						access_key_id: {
							label: 'AccessKeyId / SecretId',
						},
						access_key_secret: {
							label: 'AccessKeySecret / Token',
						},
						tts_code: {
							label: 'TTS 语音模板 ID',
						},
						called_show_number: {
							label: '主叫显号',
						},
						sdk_app_id: {
							label: '腾讯云 VoiceSdkAppid',
						},
						callback_token: {
							label: 'DTMF 回调鉴权 Token',
						},
						fallback_mobiles: {
							label: '备用外呼手机号（逗号分隔）',
						},
					},
				},
			},
			aiops: {
				openai_compatible: {
					name: 'OpenAI 兼容大模型',
					description: '通用 OpenAI Chat Completions 协议，兼容 OpenAI、DeepSeek、通义千问、智谱、SiliconFlow 及私有部署的 vLLM / Ollama。',
					fields: {
						base_url: {
							label: 'API Base URL',
							placeholder: 'https://api.deepseek.com/v1',
						},
						model: {
							label: '模型标识 (model)',
							placeholder: 'deepseek-chat / gpt-4o-mini / qwen-plus',
						},
						api_key: {
							label: 'API Key（本地 Ollama 可留空）',
							placeholder: 'sk-...',
						},
						extra_headers: {
							label: '附加请求头',
						},
					},
				},
				anthropic: {
					name: 'Anthropic Claude',
					description: '原生接入 Anthropic Messages API（支持官方或企业代理网关的 Claude Sonnet / Opus / Haiku 模型）。',
					fields: {
						base_url: {
							label: 'API Base URL',
							placeholder: 'https://api.anthropic.com/v1',
						},
						model: {
							label: '模型标识 (model)',
							placeholder: 'claude-3-5-sonnet-latest',
						},
						api_key: {
							label: 'Anthropic API Key',
							placeholder: 'sk-ant-...',
						},
						anthropic_version: {
							label: 'API Version',
							placeholder: '2023-06-01',
						},
					},
				},
				dify_workflow: {
					name: 'Dify Workflow / Chatflow',
					description: '直接调用企业私有部署的 Dify 工作流或知识库问答应用，复用内部 CMDB / RAG / SOP 编排能力。',
					fields: {
						base_url: {
							label: 'Dify API Base URL',
							placeholder: 'https://dify.internal.example.com/v1',
						},
						api_key: {
							label: 'Dify App API Key',
							placeholder: 'app-...',
						},
						app_mode: {
							label: '应用类型',
							options: {
								workflow: 'Workflow (/workflows/run)',
								chat: 'Chatflow / Agent (/chat-messages)',
							},
						},
						input_var_name: {
							label: 'Workflow 输入变量名（默认 prompt）',
							placeholder: 'prompt',
						},
						output_var_name: {
							label: 'Workflow 输出变量名（留空自动取首个文本字段）',
							placeholder: 'text / answer / result',
						},
						user_id: {
							label: '调用主体标识 (user)',
							placeholder: 'bubusentry-sre',
						},
					},
				},
				custom_http_agent: {
					name: '自定义 HTTP Agent 网关',
					description: '通用 JSON Webhook 协议，可对接 FastGPT、Coze、LangServe 或企业自研 SRE Agent 研判服务，支持 JMESPath 提取响应文本。',
					fields: {
						endpoint_url: {
							label: 'Agent 接口 URL',
							placeholder: 'https://sre-agent.internal.example.com/api/diagnose',
						},
						api_key: {
							label: 'Bearer Token / API Key',
							placeholder: '请输入鉴权密钥',
						},
						output_path: {
							label: '响应文本 JMESPath 路径',
							placeholder: 'content / data.answer / choices[0].message.content',
						},
						extra_headers: {
							label: '附加请求头',
						},
					},
				},
			},
			cmdb: {
				generic_http_cmdb: {
					name: '通用 HTTP / REST CMDB',
					description: '通过任意 JSON REST 接口拉取主机、容器或应用资产，支持分页、Token 鉴权与 JMESPath 字段映射。',
					fields: {
						assets_url: {
							label: '资产列表接口 URL',
							placeholder: 'https://cmdb.corp.local/api/v1/assets',
						},
						method: {
							label: '请求方式',
							options: {
								GET: 'GET',
								POST: 'POST',
							},
						},
						authorization: {
							label: 'Authorization 请求头',
							placeholder: 'Bearer xxx',
						},
						items_path: {
							label: '资产数组 JSON 路径',
							placeholder: 'data / results / data.items',
						},
						id_field: {
							label: '唯一标识字段',
							placeholder: 'id / asset_id / uuid',
						},
						name_field: {
							label: '资产名称字段',
							placeholder: 'hostname / name',
						},
						ip_field: {
							label: '主 IP 字段',
							placeholder: 'ip / private_ip / primary_ip',
						},
						hostname_field: {
							label: '主机名字段',
							placeholder: 'hostname / fqdn',
						},
						page_param: {
							label: '分页页码参数名',
							placeholder: 'page',
						},
						page_size_param: {
							label: '每页条数参数名',
							placeholder: 'page_size',
						},
						page_size: {
							label: '每页条数',
							placeholder: '200',
						},
					},
				},
				blueking_cmdb: {
					name: '蓝鲸 CMDB (bk-cmdb)',
					description: '支持蓝鲸 PaaS 网关（ESB / APIGW）与开源版 bk-cmdb 直连（CC v3 API）两种接入模式，拉取主机与业务集群拓扑属性。',
					fields: {
						api_mode: {
							label: '接入协议模式',
							options: {
								esb: '蓝鲸 PaaS 网关 (ESB / APIGW)',
								direct_v3: '开源版 bk-cmdb 直连 (CC v3 API)',
							},
						},
						api_base: {
							label: 'CMDB / 网关地址',
							placeholder: 'https://bkapi.corp.local/api/c/compapi/v2/cc',
						},
						bk_app_code: {
							label: '应用编码 (bk_app_code)',
							placeholder: 'ESB / APIGW 模式填写',
						},
						bk_app_secret: {
							label: '应用密钥 (bk_app_secret)',
							placeholder: 'ESB / APIGW 模式填写',
						},
						bk_username: {
							label: '调用用户名 (bk_username)',
							placeholder: 'admin',
						},
						bk_supplier_account: {
							label: '开发商账号 (bk_supplier_account)',
							placeholder: '0',
						},
						bk_biz_id: {
							label: '业务 ID (bk_biz_id)',
							placeholder: '留空拉取全局主机',
						},
					},
				},
				netbox: {
					name: 'NetBox DCIM / IPAM',
					description: '通过 NetBox REST API 拉取物理设备（Devices）与虚拟机（Virtual Machines）的站点、机柜、角色与租户属性。',
					fields: {
						api_base: {
							label: 'NetBox 服务地址',
							placeholder: 'https://netbox.corp.local',
						},
						api_token: {
							label: 'NetBox API Token',
							placeholder: 'NetBox 只读 API Token',
						},
						sync_scope: {
							label: '同步资源范围',
							options: {
								both: '物理设备与虚拟机',
								devices: '仅物理设备 (dcim/devices)',
								vms: '仅虚拟机 (virtualization/virtual-machines)',
							},
						},
						site_slug: {
							label: '按站点过滤 (site slug)',
							placeholder: '留空同步全部站点',
						},
					},
				},
				veops_cmdb: {
					name: 'VeOps CMDB',
					description: '通过开源 VeOps CMDB 搜索接口增量拉取指定 CI 类型资产，支持原生 Key/Secret SHA1 签名与 Token 鉴权。',
					fields: {
						api_base: {
							label: 'VeOps 服务地址',
							placeholder: 'https://cmdb.corp.local',
						},
						ci_type: {
							label: 'CI 模型标识 (ci_type)',
							placeholder: 'server / vserver / host / project',
						},
						api_key: {
							label: 'API Key / Access Token',
							placeholder: '请输入 API Key 或 Access Token',
						},
						api_secret: {
							label: 'API Secret（原生 SHA1 签名）',
							placeholder: '填写后自动计算签名',
						},
						query: {
							label: '附加筛选表达式 (q)',
							placeholder: '_type:server,env:prod',
						},
					},
				},
			},
			identity: {
				wecom_directory: {
					name: '企业微信（自建应用同步 / 扫码 SSO / 验证码）',
					description: '使用企业自建应用 Secret 与 AgentID 同步可见范围内的部门与员工并绑定企微账号；支持扫码 SSO 及应用推送登录验证码。',
					fields: {
						corp_id: {
							label: '企业 ID (CorpID)',
							placeholder: 'wwxxxxxxxxxxxxxxxx',
						},
						corp_secret: {
							label: '自建应用 Secret',
							placeholder: '请输入企业自建应用 Secret',
						},
						agent_id: {
							label: '自建应用 AgentID',
							placeholder: '1000002',
						},
						root_dept_id: {
							label: '同步根部门 ID',
							placeholder: '留空按可见范围拉取',
						},
						sso_mode: {
							label: '扫码 / 授权登录模式',
							options: {
								wwlogin: 'PC 浏览器二维码扫码登录 (wwlogin)',
								oauth2_privateinfo: '企微客户端内嵌授权 (snsapi_privateinfo)',
							},
						},
						sso_redirect_uri: {
							label: '自定义 SSO 回调 URL',
							placeholder: 'https://alert.example.com/',
						},
						api_base: {
							label: '企微 API 地址',
							placeholder: 'https://qyapi.weixin.qq.com',
						},
					},
				},
				feishu_directory: {
					name: '飞书（组织架构同步 / 扫码 SSO / 验证码）',
					description: '自动同步飞书通讯录部门树与员工并绑定飞书账号；支持飞书 OAuth2 扫码登录，以及应用机器人推送登录验证码。',
					fields: {
						app_id: {
							label: '应用 App ID',
							placeholder: 'cli_xxxxxxxxxxxxxxxx',
						},
						app_secret: {
							label: '应用 App Secret',
							placeholder: '请输入飞书自建应用 App Secret',
						},
						root_dept_id: {
							label: '同步根部门 ID',
							placeholder: '0',
						},
						sso_redirect_uri: {
							label: '自定义 SSO 回调 URL',
							placeholder: 'https://alert.example.com/',
						},
						api_base: {
							label: '开放平台 API 地址',
							placeholder: 'https://open.feishu.cn',
						},
					},
				},
				dingtalk_directory: {
					name: '钉钉（组织架构同步 / 扫码 SSO / 验证码）',
					description: '自动同步钉钉部门树与员工并绑定钉钉账号；支持钉钉 OAuth2 扫码登录，以及通过工作通知推送登录验证码。',
					fields: {
						app_key: {
							label: 'AppKey / ClientId',
							placeholder: 'dingxxxxxxxxxxxxxxxx',
						},
						app_secret: {
							label: 'AppSecret / Secret',
							placeholder: '请输入钉钉应用 AppSecret',
						},
						agent_id: {
							label: '应用 AgentId',
							placeholder: '请输入应用 AgentId',
						},
						root_dept_id: {
							label: '同步根部门 ID',
							placeholder: '1',
						},
						sso_redirect_uri: {
							label: '自定义 SSO 回调 URL',
							placeholder: 'https://alert.example.com/',
						},
						api_base: {
							label: '开放平台 API 地址',
							placeholder: 'https://oapi.dingtalk.com',
						},
					},
				},
				generic_http_directory: {
					name: '通用 HTTP / REST 企业目录（HR / IAM）',
					description: '对接企业内部 HR、IAM、IDaaS 或自研通讯录 HTTP JSON 接口，支持自定义字段路径、鉴权 Header 与验证码 Webhook。',
					fields: {
						departments_url: {
							label: '部门列表接口 URL',
							placeholder: 'https://iam.corp.local/api/departments',
						},
						users_url: {
							label: '员工列表接口 URL',
							placeholder: 'https://iam.corp.local/api/users',
						},
						authorization: {
							label: 'Authorization 请求头',
							placeholder: 'Bearer xxx',
						},
						departments_data_path: {
							label: '部门数组 JSON 路径',
							placeholder: 'data / items',
						},
						users_data_path: {
							label: '员工数组 JSON 路径',
							placeholder: 'data / items',
						},
						im_profile_field_override: {
							label: '回填 IM 外部身份提供方',
							options: {
								__empty__: '不回填 IM 外部身份',
								wecom: '回填至企业微信 UserID',
								feishu: '回填至飞书 OpenID / UserID',
								dingtalk: '回填至钉钉 UserID',
							},
						},
						login_code_webhook_url: {
							label: '验证码推送 Webhook',
							placeholder: 'https://iam.corp.local/hooks/login-code',
						},
					},
				},
				ldap_directory: {
					name: 'LDAP / Active Directory 企业目录',
					description: '面向私有化环境，从 OpenLDAP / Microsoft AD 同步组织单元（OU）与员工账号。',
					fields: {
						server_uri: {
							label: 'LDAP 服务器地址',
							placeholder: 'ldaps://ad.corp.local:636',
						},
						bind_dn: {
							label: 'Bind DN',
							placeholder: 'cn=readonly,dc=corp,dc=local',
						},
						bind_password: {
							label: 'Bind 密码',
							placeholder: '请输入只读绑定账号密码',
						},
						base_dn: {
							label: 'Base DN',
							placeholder: 'dc=corp,dc=local',
						},
						dept_filter: {
							label: '部门过滤规则',
						},
						user_filter: {
							label: '员工过滤规则',
						},
						uid_attr: {
							label: '账号属性',
						},
						name_attr: {
							label: '姓名属性',
						},
						mobile_attr: {
							label: '手机属性',
						},
						email_attr: {
							label: '邮箱属性',
						},
					},
				},
			},
			openplatform: {
				generic_webhook: {
					name: '通用事件 Webhook',
					description: '向任意 HTTP/HTTPS 接口推送实时故障与告警事件，支持 HMAC-SHA256 签名、自定义 Header 与 Jinja2 模板。',
					fields: {
						url: {
							label: '目标回调地址 (URL)',
							placeholder: 'https://itsm.example.com/hooks/bubusentry',
						},
						method: {
							label: 'HTTP 方法',
							options: {
								POST: 'POST',
								PUT: 'PUT',
							},
						},
						secret: {
							label: '签名密钥 (HMAC-SHA256)',
							placeholder: '配置后自动附带 X-BubuSentry-Signature 请求头',
						},
						custom_headers: {
							label: '自定义请求头 (Headers)',
							placeholder: 'Authorization / X-Tenant-Id',
						},
						payload_template: {
							label: '自定义 JSON 模板 (Jinja2)',
							placeholder: '留空发送标准 JSON 事件信封',
						},
					},
				},
				jira: {
					name: 'Jira 工单同步',
					description: '故障触发自动在 Jira 创建工单并回存单号；后续认领、转派、解决事件自动同步评论到同一张 Jira 工单。',
					fields: {
						base_url: {
							label: 'Jira 站点地址',
							placeholder: 'https://your-site.atlassian.net',
						},
						email: {
							label: 'Jira 账号邮箱',
							placeholder: '请输入 Jira 账号邮箱',
						},
						api_token: {
							label: 'Jira API Token',
							placeholder: 'Atlassian API Token',
						},
						project_key: {
							label: '目标项目 Key',
							placeholder: 'OPS',
						},
						issue_type: {
							label: '工单类型 (Issue Type)',
							placeholder: 'Incident / Bug / Task',
						},
					},
				},
				jenkins_job: {
					name: 'Jenkins 自动自愈',
					description: '命中特定告警或故障条件时自动触发 Jenkins 参数化构建任务（如清理磁盘、重启实例或扩容自愈）。',
					fields: {
						job_url: {
							label: 'Jenkins Job 地址',
							placeholder: 'https://jenkins.example.com/job/auto-heal',
						},
						username: {
							label: 'Jenkins 用户名',
							placeholder: 'sre-bot',
						},
						api_token: {
							label: 'Jenkins API Token',
							placeholder: '请输入用户 API Token',
						},
						job_token: {
							label: 'Job 触发 Token',
							placeholder: '请输入远程构建令牌',
						},
						extra_params: {
							label: '附加构建参数',
							placeholder: 'ACTION=clean_disk',
						},
					},
				},
				gitlab_pipeline: {
					name: 'GitLab CI 流水线',
					description: '通过 GitLab Pipeline Trigger Token 自动拉起应急回滚、诊断收集或自愈流水线并回存 Pipeline 链接。',
					fields: {
						base_url: {
							label: 'GitLab 地址',
							placeholder: 'https://gitlab.example.com',
						},
						project_id: {
							label: 'Project ID',
							placeholder: '1024',
						},
						ref: {
							label: '目标分支 / Tag (ref)',
							placeholder: 'main',
						},
						trigger_token: {
							label: 'Pipeline Trigger Token',
							placeholder: 'glptt-...',
						},
						extra_variables: {
							label: '附加流水线变量',
							placeholder: 'RUNBOOK=restart_service',
						},
					},
				},
			},
			outboundEventGroups: {
				incident: '故障生命周期',
				alert: '告警生命周期',
			},
			outboundEvents: {
				incident_created: '故障创建',
				incident_acknowledged: '故障认领 (Ack)',
				incident_unacked: '取消认领',
				incident_reassigned: '故障转派',
				incident_snoozed: '暂停通知 (Snooze)',
				incident_woken: '恢复通知 (Wake)',
				incident_commented: '新增故障评论',
				incident_merged: '故障合并',
				incident_resolved: '故障解决',
				incident_reopened: '故障重开',
				alert_created: '新告警触发',
				alert_handled: '告警人工处置',
				alert_closed: '告警关闭',
				alert_resolved: '告警源自动恢复',
			},
			apiKeyScopes: {
				alerts_read: {
					label: '告警只读',
					group: '告警与故障',
					desc: '查询实时告警列表、标签统计与操作记录',
				},
				alerts_write: {
					label: '告警处置',
					group: '告警与故障',
					desc: '处理、观察、忽略、关闭告警及增删标签（含只读）',
				},
				incidents_read: {
					label: '故障只读',
					group: '告警与故障',
					desc: '查询故障单、时间线与关联告警',
				},
				incidents_write: {
					label: '故障响应',
					group: '告警与故障',
					desc: '建单、认领、转派、暂停、解决、评论与合并（含只读）',
				},
				changes_read: {
					label: '变更事件只读',
					group: '告警与故障',
					desc: '查询发版、配置与基础设施变更事件列表',
				},
				changes_write: {
					label: '变更事件上报',
					group: '告警与故障',
					desc: '供 CI/CD 流水线上报发版与配置变更事件（含只读）',
				},
				silences_read: {
					label: '静默只读',
					group: '告警治理',
					desc: '查看静默屏蔽规则',
				},
				silences_write: {
					label: '静默管理',
					group: '告警治理',
					desc: 'CI/CD 发版前自动创建或修改静默窗口（含只读）',
				},
				oncall_read: {
					label: '值班只读',
					group: '值班与度量',
					desc: '查询当前值班人、排班日历与升级策略',
				},
				oncall_write: {
					label: '值班排班管理',
					group: '值班与度量',
					desc: '创建或调整排班表、替班覆盖与服务日历（含只读）',
				},
				statuspage_read: {
					label: '状态页只读',
					group: '状态页与对外通报',
					desc: '查询状态页、服务组件与对外通报记录',
				},
				statuspage_write: {
					label: '状态页管理',
					group: '状态页与对外通报',
					desc: '发布或更新对外状态页通报与组件状态（含只读）',
				},
				analytics_read: {
					label: '度量报表只读',
					group: '值班与度量',
					desc: '拉取降噪比、MTTA/MTTR、噪声 TopN 与绩效数据',
				},
				integrations_read: {
					label: '接入源只读',
					group: '配置治理',
					desc: '查看空间接入源配置与调试记录',
				},
				config_read: {
					label: '空间配置只读',
					group: '配置治理',
					desc: '查看路由、抑制、丢弃、富化、心跳、拓扑、通知与 AI 等空间配置',
				},
				config_write: {
					label: '空间配置管理（高危）',
					group: '配置治理',
					desc: '读写路由、抑制、丢弃、富化、心跳、拓扑、通知、状态页与出站集成等配置',
				},
			},
			aiopsBuiltinTools: {
				query_related_alerts: {
					label: '查询同域关联告警',
					description: '按主机、服务名、标签键值或关键词查询当前空间最近 N 分钟的实时告警，用于识别级联风暴或同类异常。',
				},
				query_recent_changes: {
					label: '查询近期 CI/CD 变更',
					description: '查询当前空间最近 N 小时内的发布、配置变更或基础设施变更事件，排查是否由变更诱发故障。',
				},
				query_cmdb_asset: {
					label: '查询 CMDB 本地资产档案',
					description: '按 IP、主机名或应用关键词查询本地同步的 CMDB 资产信息（归属业务、负责人、机架、集群与原始属性）。',
				},
				search_runbooks: {
					label: '检索排查手册 (Runbook)',
					description: '按关键词或分类检索当前空间已维护的 SRE 排查手册与止血 SOP。',
				},
				search_similar_postmortems: {
					label: '检索历史相似复盘',
					description: '按关键词检索当前空间历史复盘报告与已解决故障，复用历史根因结论与恢复方案。',
				},
				get_incident_timeline: {
					label: '查询故障单时间线',
					description: '按故障单 ID 或单号获取其最近时间线记录、人工处理备注与关联告警概要。',
				},
			},
		},
	},
};
