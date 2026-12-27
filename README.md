# AI Buddy

提供对话、工作与生图能力，支持 MCP、知识库、技能和 IM 通道，由后端运行 AI 服务，管理后台维护全站资源，客户端承载用户操作

[查看系统架构图](架构.svg)

本插件与基础 `ai` 插件互斥，不要同时安装

可选的配套插件：`ai_buddy_group`（资源分组与可见性）和 `ai_buddy_billing`（价格、用量、余额和预算）。两者都通过 `depends_on` 依赖本插件，按需安装即可，不安装或停用不影响本插件独立运行

管理后台按需安装对应扩展，桌面客户端使用同一安装包。分组权限由服务端执行，客户端直接使用有权访问的资源。只有服务端提供计费功能时，客户端才显示用量与计费入口并读取账户数据

## 插件类型

- 应用级插件

## 配置说明

在 `backend/.env` 中添加以下内容：

```env
# [ Plugin ] ai_buddy
AI_BUDDY_MCP_INTERNAL_ENDPOINTS='{}'
AI_BUDDY_QDRANT_URL='http://127.0.0.1:6333'
AI_BUDDY_QDRANT_API_KEY=''
# 云端使用 OpenSandbox + Kata，留空服务地址时关闭云端工具
AI_BUDDY_OPENSANDBOX_DOMAIN='127.0.0.1:8090'
AI_BUDDY_OPENSANDBOX_API_KEY='ai-buddy-opensandbox-local'
AI_BUDDY_OPENSANDBOX_PROTOCOL='http'
AI_BUDDY_BAIDU_API_KEY=''
AI_BUDDY_DOUBAO_API_KEY=''
AI_BUDDY_BOCHA_API_KEY=''
AI_BUDDY_EXA_API_KEY=''
AI_BUDDY_KEENABLE_API_KEY=''
AI_BUDDY_TAVILY_API_KEY=''
AI_BUDDY_UNSTRUCTURED_API_KEY=''
AI_BUDDY_MARKITDOWN_DOCINTEL_ENDPOINT=''
AI_BUDDY_MARKITDOWN_DOCINTEL_API_KEY=''
AI_BUDDY_MINERU_API_KEY=''
AI_BUDDY_OPEN_MINERU_API_URL=''
AI_BUDDY_OPEN_MINERU_API_KEY=''
AI_BUDDY_DOC2X_API_KEY=''
AI_BUDDY_MISTRAL_API_KEY=''
AI_BUDDY_PADDLEOCR_API_URL=''
```

插件目录下 `plugin.toml` 的 `[settings]` 中包含以下内容：

```toml
[settings]
AI_BUDDY_COMPACTION_KEEP_MESSAGES = 40
AI_BUDDY_COMPACTION_MAX_MESSAGES = 80
AI_BUDDY_HTTP_MAX_RETRIES = 5
AI_BUDDY_MCP_MAX_RETRIES = 1
AI_BUDDY_DOCUMENT_EXTRACT_BACKEND = "native"
AI_BUDDY_UNSTRUCTURED_API_URL = "https://api.unstructuredapp.io/general/v0/general"
AI_BUDDY_DOC2X_API_URL = "https://v2.doc2x.noedgeai.com"
AI_BUDDY_MISTRAL_API_URL = "https://api.mistral.ai"
AI_BUDDY_EMBEDDING_BACKEND = "remote"
AI_BUDDY_ONNX_EMBEDDING_MODEL = "BAAI/bge-small-zh-v1.5"
AI_BUDDY_OCR_BACKEND = "onnx"
AI_BUDDY_RAG_CHUNK_CHARS = 500
AI_BUDDY_RAG_CHUNK_OVERLAP = 80
AI_BUDDY_RAG_TOP_K = 6
AI_BUDDY_QDRANT_COLLECTION = "ai_buddy_knowledge"
AI_BUDDY_AGENT_INSTRUMENTATION_ENABLED = false
AI_BUDDY_AGENT_INCLUDE_TOOL_RETURN_SCHEMAS = false
AI_BUDDY_AGENT_THREAD_EXECUTOR_MAX_WORKERS = 8
AI_BUDDY_AGENT_STEP_PERSISTENCE_ENABLED = true
AI_BUDDY_AGENT_FALLBACK_MODELS = ""
AI_BUDDY_AGENT_DYNAMIC_SUBAGENTS_ENABLED = true
AI_BUDDY_AGENT_DYNAMIC_SUBAGENTS_MAX = 3
AI_BUDDY_AGENT_SUBAGENT_REQUEST_LIMIT = 12
AI_BUDDY_AGENT_SUBAGENT_TOOL_CALLS_LIMIT = 24
AI_BUDDY_AGENT_SUBAGENT_TOKEN_LIMIT = 120000
AI_BUDDY_AGENT_DURABILITY_ENABLED = false
AI_BUDDY_AGENT_DURABILITY_RECOVERY_ENABLED = true
AI_BUDDY_AGENT_DURABILITY_RECOVERY_INTERVAL_SECONDS = 60
AI_BUDDY_AGENT_DURABILITY_STALE_SECONDS = 60
AI_BUDDY_AGENT_RUN_TIMEOUT_SECONDS = 3600
AI_BUDDY_AGENT_TOOL_TIMEOUT_SECONDS = 600
AI_BUDDY_AGENT_RETRIES = 1
AI_BUDDY_OBJECT_GC_GRACE_HOURS = 24
AI_BUDDY_OBJECT_GC_INTERVAL_SECONDS = 0
AI_BUDDY_ATTACHMENT_MAX_BYTES = 20971520
AI_BUDDY_KNOWLEDGE_MAX_FILES = 200
AI_BUDDY_KNOWLEDGE_MAX_TOTAL_BYTES = 104857600
AI_BUDDY_KNOWLEDGE_MAX_PDF_PAGES = 200
AI_BUDDY_KNOWLEDGE_MAX_IMAGES = 200
AI_BUDDY_KNOWLEDGE_MAX_IMAGE_BYTES = 20971520
AI_BUDDY_KNOWLEDGE_MAX_IMAGE_PIXELS = 40000000
AI_BUDDY_OCR_TIMEOUT_SECONDS = 300
AI_BUDDY_AGENT_BASH_TIMEOUT_SECONDS = 30
AI_BUDDY_AGENT_MAX_FILE_BYTES = 1000000
AI_BUDDY_AGENT_SANDBOX_IMAGE = "fba-ai-buddy-sandbox:latest"
AI_BUDDY_AGENT_SANDBOX_CPU = "1"
AI_BUDDY_AGENT_SANDBOX_MEMORY = "2Gi"
AI_BUDDY_AGENT_SANDBOX_TIMEOUT_MINUTES = 30
AI_BUDDY_MCP_OAUTH_REDIRECT_URI = ""
```

当前项目的 `backend/core/conf.py` 已包含以下字段：

```python
##################################################
# [ Plugin ] ai_buddy
##################################################
# .env
AI_BUDDY_MCP_INTERNAL_ENDPOINTS: dict[str, str] = {}
AI_BUDDY_QDRANT_URL: str = 'http://127.0.0.1:6333'
AI_BUDDY_QDRANT_API_KEY: str = ''
AI_BUDDY_OPENSANDBOX_DOMAIN: str = ''
AI_BUDDY_OPENSANDBOX_API_KEY: str = ''
AI_BUDDY_OPENSANDBOX_PROTOCOL: Literal['http', 'https'] = 'http'
AI_BUDDY_BAIDU_API_KEY: str = ''
AI_BUDDY_DOUBAO_API_KEY: str = ''
AI_BUDDY_BOCHA_API_KEY: str = ''
AI_BUDDY_EXA_API_KEY: str = ''
AI_BUDDY_KEENABLE_API_KEY: str = ''
AI_BUDDY_TAVILY_API_KEY: str = ''
AI_BUDDY_UNSTRUCTURED_API_KEY: str = ''
AI_BUDDY_MARKITDOWN_DOCINTEL_ENDPOINT: str = ''
AI_BUDDY_MARKITDOWN_DOCINTEL_API_KEY: str = ''
AI_BUDDY_MINERU_API_KEY: str = ''
AI_BUDDY_OPEN_MINERU_API_URL: str = ''
AI_BUDDY_OPEN_MINERU_API_KEY: str = ''
AI_BUDDY_DOC2X_API_KEY: str = ''
AI_BUDDY_MISTRAL_API_KEY: str = ''
AI_BUDDY_PADDLEOCR_API_URL: str = ''

# 基础配置（in plugin.toml）
AI_BUDDY_COMPACTION_KEEP_MESSAGES: int
AI_BUDDY_COMPACTION_MAX_MESSAGES: int
AI_BUDDY_HTTP_MAX_RETRIES: int
AI_BUDDY_MCP_MAX_RETRIES: int
AI_BUDDY_DOCUMENT_EXTRACT_BACKEND: str
AI_BUDDY_UNSTRUCTURED_API_URL: str
AI_BUDDY_DOC2X_API_URL: str
AI_BUDDY_MISTRAL_API_URL: str
AI_BUDDY_EMBEDDING_BACKEND: str
AI_BUDDY_ONNX_EMBEDDING_MODEL: str
AI_BUDDY_OCR_BACKEND: str
AI_BUDDY_RAG_CHUNK_CHARS: int
AI_BUDDY_RAG_CHUNK_OVERLAP: int
AI_BUDDY_RAG_TOP_K: int
AI_BUDDY_QDRANT_COLLECTION: str
AI_BUDDY_AGENT_INSTRUMENTATION_ENABLED: bool
AI_BUDDY_AGENT_INCLUDE_TOOL_RETURN_SCHEMAS: bool
AI_BUDDY_AGENT_THREAD_EXECUTOR_MAX_WORKERS: int
AI_BUDDY_AGENT_STEP_PERSISTENCE_ENABLED: bool
AI_BUDDY_AGENT_FALLBACK_MODELS: str
AI_BUDDY_AGENT_DYNAMIC_SUBAGENTS_ENABLED: bool
AI_BUDDY_AGENT_DYNAMIC_SUBAGENTS_MAX: int
AI_BUDDY_AGENT_SUBAGENT_REQUEST_LIMIT: int
AI_BUDDY_AGENT_SUBAGENT_TOOL_CALLS_LIMIT: int
AI_BUDDY_AGENT_SUBAGENT_TOKEN_LIMIT: int
AI_BUDDY_AGENT_DURABILITY_ENABLED: bool
AI_BUDDY_AGENT_DURABILITY_RECOVERY_ENABLED: bool
AI_BUDDY_AGENT_DURABILITY_RECOVERY_INTERVAL_SECONDS: int
AI_BUDDY_AGENT_DURABILITY_STALE_SECONDS: int
AI_BUDDY_AGENT_RUN_TIMEOUT_SECONDS: int
AI_BUDDY_AGENT_TOOL_TIMEOUT_SECONDS: int
AI_BUDDY_AGENT_RETRIES: int
AI_BUDDY_OBJECT_GC_GRACE_HOURS: int
AI_BUDDY_OBJECT_GC_INTERVAL_SECONDS: int
AI_BUDDY_ATTACHMENT_MAX_BYTES: int
AI_BUDDY_KNOWLEDGE_MAX_FILES: int
AI_BUDDY_KNOWLEDGE_MAX_TOTAL_BYTES: int
AI_BUDDY_KNOWLEDGE_MAX_PDF_PAGES: int
AI_BUDDY_KNOWLEDGE_MAX_IMAGES: int
AI_BUDDY_KNOWLEDGE_MAX_IMAGE_BYTES: int
AI_BUDDY_KNOWLEDGE_MAX_IMAGE_PIXELS: int
AI_BUDDY_OCR_TIMEOUT_SECONDS: int
AI_BUDDY_AGENT_BASH_TIMEOUT_SECONDS: int
AI_BUDDY_AGENT_MAX_FILE_BYTES: int
AI_BUDDY_AGENT_SANDBOX_IMAGE: str
AI_BUDDY_AGENT_SANDBOX_CPU: str
AI_BUDDY_AGENT_SANDBOX_MEMORY: str
AI_BUDDY_AGENT_SANDBOX_TIMEOUT_MINUTES: int
AI_BUDDY_MCP_OAUTH_REDIRECT_URI: str
```

## 配置项说明

- `AI_BUDDY_COMPACTION_KEEP_MESSAGES`：控制压缩后保留的最近消息数
- `AI_BUDDY_COMPACTION_MAX_MESSAGES`：控制触发历史压缩的消息数阈值
- `AI_BUDDY_HTTP_MAX_RETRIES`：控制模型供应商 HTTP 请求的最大重试次数
- `AI_BUDDY_MCP_MAX_RETRIES`：控制 MCP 工具调用的最大重试次数
- `AI_BUDDY_DOCUMENT_EXTRACT_BACKEND`：控制知识文档抽取后端
- `AI_BUDDY_UNSTRUCTURED_API_URL`：控制 Unstructured API 地址
- `AI_BUDDY_DOC2X_API_URL`：控制 Doc2X API 地址
- `AI_BUDDY_MISTRAL_API_URL`：控制 Mistral API 地址
- `AI_BUDDY_EMBEDDING_BACKEND`：控制新库及使用默认配置的候选方案的向量化方式
- `AI_BUDDY_ONNX_EMBEDDING_MODEL`：控制 RAG 默认使用的本地 ONNX 向量模型
- `AI_BUDDY_OCR_BACKEND`：控制后台管理的服务端 OCR 后端，可选 `paddleocr`、`onnx`、`vision`、`mistral`，不包含服务器系统 OCR，也不会自动回退
- `AI_BUDDY_RAG_CHUNK_CHARS`：控制知识切片的字符长度
- `AI_BUDDY_RAG_CHUNK_OVERLAP`：控制相邻知识切片的重叠字符数
- `AI_BUDDY_RAG_TOP_K`：控制知识语义检索返回的条数
- `AI_BUDDY_QDRANT_COLLECTION`：控制新版本的 Qdrant 集合前缀，修改后旧版本仍读取原集合
- `AI_BUDDY_AGENT_INSTRUMENTATION_ENABLED`：控制是否用 Pydantic AI 原生 OTel 追踪主代理、子代理、模型请求和工具调用，省略消息正文与二进制内容
- `AI_BUDDY_AGENT_INCLUDE_TOOL_RETURN_SCHEMAS`：控制是否把工具返回结构告知模型
- `AI_BUDDY_AGENT_THREAD_EXECUTOR_MAX_WORKERS`：控制同步工具共享线程池的最大线程数
- `AI_BUDDY_AGENT_STEP_PERSISTENCE_ENABLED`：控制是否持久化每步快照、事件和工具副作用台账，关闭后对话历史检索能力一并停用
- `AI_BUDDY_AGENT_FALLBACK_MODELS`：控制主模型失败时依次尝试的备用模型，格式为逗号分隔的供应商 ID 与模型 ID 组合
- `AI_BUDDY_AGENT_DYNAMIC_SUBAGENTS_ENABLED`：控制模型能否在运行中创建临时子代理
- `AI_BUDDY_AGENT_DYNAMIC_SUBAGENTS_MAX`：控制单轮运行最多可创建的临时子代理数量
- `AI_BUDDY_AGENT_SUBAGENT_REQUEST_LIMIT`：限制单次委派的模型请求次数
- `AI_BUDDY_AGENT_SUBAGENT_TOOL_CALLS_LIMIT`：限制单次委派的工具调用次数
- `AI_BUDDY_AGENT_SUBAGENT_TOKEN_LIMIT`：限制单次委派的累计输入和输出 Token 数
- `AI_BUDDY_AGENT_DURABILITY_ENABLED`：控制是否启用容灾执行，开启后记录步骤快照，被中断的对话由后台任务从快照续跑
- `AI_BUDDY_AGENT_DURABILITY_RECOVERY_ENABLED`：控制是否开启容灾巡检后台任务，用于兜底恢复卡在等待状态的容灾工作流
- `AI_BUDDY_AGENT_DURABILITY_RECOVERY_INTERVAL_SECONDS`：控制容灾巡检后台任务的扫描间隔秒数
- `AI_BUDDY_AGENT_DURABILITY_STALE_SECONDS`：控制助手消息静默多久判定为中断并触发恢复
- `AI_BUDDY_AGENT_RUN_TIMEOUT_SECONDS`：控制单次运行的默认时限，客户端传入的执行时限不能超过它
- `AI_BUDDY_AGENT_TOOL_TIMEOUT_SECONDS`：控制普通函数工具执行时限，人工交互单独计时
- `AI_BUDDY_AGENT_RETRIES`：控制 Agent 层的工具与输出校验重试次数，网络重试只由 `AI_BUDDY_HTTP_MAX_RETRIES` 负责，两层互不叠加
- `AI_BUDDY_OBJECT_GC_GRACE_HOURS`：控制统一对象失去全部引用后，墓碑保留多久才允许物理删除
- `AI_BUDDY_OBJECT_GC_INTERVAL_SECONDS`：控制后台物理回收无引用对象的间隔秒数，0 表示关闭，只能手动回收
- `AI_BUDDY_ATTACHMENT_MAX_BYTES`：控制暂存附件（上传或远程下载）的字节数上限
- `AI_BUDDY_KNOWLEDGE_MAX_FILES`：控制知识库单次导入的文件数量上限
- `AI_BUDDY_KNOWLEDGE_MAX_TOTAL_BYTES`：控制知识库单次导入的文件总字节数上限
- `AI_BUDDY_KNOWLEDGE_MAX_PDF_PAGES`：控制单个 PDF 的最大解析页数
- `AI_BUDDY_KNOWLEDGE_MAX_IMAGES`：控制单次导入累计解析的图片数量上限
- `AI_BUDDY_KNOWLEDGE_MAX_IMAGE_BYTES`：控制单张图片的字节数上限
- `AI_BUDDY_KNOWLEDGE_MAX_IMAGE_PIXELS`：控制单次导入累计解析的图片像素总数
- `AI_BUDDY_OCR_TIMEOUT_SECONDS`：控制服务端 OCR 的超时秒数
- `AI_BUDDY_AGENT_BASH_TIMEOUT_SECONDS`：控制工作区命令的执行超时
- `AI_BUDDY_AGENT_MAX_FILE_BYTES`：控制工作区单文件读写大小上限
- `AI_BUDDY_AGENT_SANDBOX_IMAGE`：控制新建 OpenSandbox 沙箱使用的镜像，升级沙箱镜像后必须重新构建，旧镜像缺少文档处理依赖
- `AI_BUDDY_AGENT_SANDBOX_CPU`：控制 OpenSandbox 沙箱 CPU 限额
- `AI_BUDDY_AGENT_SANDBOX_MEMORY`：控制 OpenSandbox 沙箱内存限额
- `AI_BUDDY_AGENT_SANDBOX_TIMEOUT_MINUTES`：控制 OpenSandbox 沙箱存活时间
- `AI_BUDDY_MCP_OAUTH_REDIRECT_URI`：控制 MCP OAuth 授权回调地址
- `AI_BUDDY_MCP_INTERNAL_ENDPOINTS` 将内置 MCP 的完整 URL 映射到固定私网 IP。例如 `{"https://tools.corp.example/mcp":"10.10.1.20"}`。默认关闭，个人配置和 OAuth 端点仍以公网规则校验

## 使用方式

安装前请核对依赖约束。当前 xAI SDK 需要 `packaging>=25,<26`，与要求 `packaging>=26.4` 的主项目版本无法在同一环境中解析依赖

1. 安装并启用参数配置、S3 和 AI Buddy 插件，完成数据库初始化
2. 如需测试数据，先启动后端，等待内置技能同步完成，再运行[测试数据导入脚本](scripts/import_test_data.py)
3. 安装配套前端插件，在后台配置默认 S3 存储、供应商和默认模型，在客户端选择模型和助手发起对话
4. 云端工作模式使用自部署的 OpenSandbox 和 Kata。上线前替换示例密钥，确认工作容器使用 `kata` 运行时且无法访问外网。桌面端可在通用设置中启用本地沙箱
5. 按需开启 `AI_BUDDY_AGENT_DURABILITY_ENABLED` 保存步骤快照，同时启用 `AI_BUDDY_AGENT_DURABILITY_RECOVERY_ENABLED` 后可自动续跑符合条件的中断任务

已有环境升级联网搜索时，按主键模式执行[自增增量脚本](sql/postgresql/upgrade_web_search.sql)或[雪花增量脚本](sql/postgresql/upgrade_web_search_snowflake.sql)。两个脚本都只补缺少的参数。新安装由初始化脚本写入。后台 AI 配置中的「搜索引擎配置」可维护引擎、密钥、域名和用量。系统参数中的 AI 配置优先于环境变量

- 客户端输入框的「联网搜索」默认关闭，关闭时不加载搜索与网页读取工具。开启后由 AI 按需检索，内部问题优先使用授权知识库。开关沿用客户端偏好，涉及机密时请同时检查已授权的 MCP、工作区和其他网络工具
- 在「搜索引擎配置」填写密钥并设置优先级。默认仅国内，按百度千帆、豆包搜索、博查的顺序尝试。豆包使用联网搜索 Custom 版 API Key。清空优先级可保留密钥并移出搜索顺序，旧版本已停用的服务升级后优先级留空。免密钥的 Keenable 和 DuckDuckGo 默认不参与调度，使用前需设置优先级并确认搜索范围
- 在「搜索策略」统一选择搜索方式。智能搜索每轮最多调用三次，深度搜索默认最多五次，均要求模型支持工具调用。模型原生搜索需供应商支持，无法应用本地检索词过滤、区域、域名和统计规则，设置屏蔽域名时不可选
- 服务端搜索使用模型生成的公开检索词，拦截常见敏感信息并过滤返回域名。过滤规则无法识别全部企业秘密
- 搜索统计只保存每日聚合数据，保留七天，当天展示调用量、响应耗时、失败率和按千次调用单价估算的费用。费用不含原生搜索、模型调用和第三方套餐折扣

已有 PostgreSQL 库升级前请先执行[模型能力增量脚本](sql/postgresql/upgrade_model_architecture.sql)，再配套更新后端和管理端。已启用计费插件的环境请一并更新计费插件和任务进程

在「模型服务」中，供应商拉取负责发现模型，新建和批量添加时仅按可信目录补全空缺。已有模型通过「同步模型能力」预览差异，默认范围为当前供应商。预览仅限本人使用，十分钟内有效，提交后失效。人工配置、来源不明的已有值、兼容网关和类型变更需要逐项确认。已被业务引用的模型不能通过同步更改类型。同步不修改价格、启停状态或知识库索引

在 AI Buddy 插件根目录执行以下任一命令，`uv run` 会自动准备脚本依赖。脚本按 `--database-url`、`TEST_DATABASE_URL`、后端开发环境（`ENVIRONMENT=dev`）数据库配置的顺序选择连接，请先确认目标是测试库

```bash
# 交互选择主键模式
uv run scripts/import_test_data.py
# 自增主键
uv run scripts/import_test_data.py auto
# 雪花主键
uv run scripts/import_test_data.py --mode snow
```

脚本校验主键模式后，在同一事务中执行 `sql/postgresql/test_data/auto` 或 `sql/postgresql/test_data/snow` 下的 6 份 SQL。重复导入保留已有资源，任一脚本失败时整批回滚

在「知识库 → 索引版本」估算费用、准备并发布检索方案。新建时可自动选择模型或仅使用关键词。修改候选方案后，已有版本继续服务。使用早期索引表且缺少 `details` 列或仍有旧版非空样本列的环境须先运行 [PostgreSQL 增量脚本](sql/postgresql/upgrade_knowledge_index.sql)。操作步骤见[知识库升级与发布](knowledge.md)

### MCP 配置与共享

远程 MCP 的请求头使用 `TOKEN_SECRET_KEY` 加密，各实例使用同一密钥，换钥前需迁移密文。请通过请求头或 OAuth 传递凭据，端点地址以明文保存

- 后端仅连接 SSE 和 Streamable HTTP 服务。STDIO 由桌面客户端在本机配置和启动。模型通过 AG-UI 接收工具定义，调用时等待桌面端确认并回传结果。旧的 STDIO 配置不会下发或执行
- 启用分组插件时，通过公共授权或共享组开放服务。未启用分组插件时，启用的内置 MCP 对所有登录用户开放。员工可直接使用，配置 OAuth 的服务需要本人连接
- 管理端单独保存新增或变更的内置 HTTPS 地址后会尝试发现 OAuth 服务，含查询参数、自定义请求头或已配置内网映射时跳过。发现只读取公开元数据。启用个人授权前请配置 `AI_BUDDY_MCP_OAUTH_REDIRECT_URI`，超级管理员确认注册端点后由后端注册客户端，无法自动注册时可手动配置
- 工具策略支持允许、每次确认和停用。按原始工具名设置，未指定的工具跟随默认策略。聊天默认确认写操作和未明确声明只读的调用，应用写操作需要一次性审批。管理员可查看当日调用次数、失败次数和平均耗时

### MCP 测试数据

默认启用三项公开查询。服务商会收到查询参数，请只使用公开关键词、城市、日期和币种等必要信息。导入时，专家只关联当时已启用的服务

| 服务 | 员工使用场景 | 接入方式 |
| --- | --- | --- |
| [公开资料查询](https://exa.ai/mcp) | 查办事材料、场馆开放时间、公开报价 | 已启用，仅开放搜索 |
| [航班比价](https://www.kiwi.com/stories/kiwi-mcp-connector/) | 比较起降时间、中转次数和票价 | 已启用，仅开放航班查询 |
| [汇率换算](https://frankfurter.dev/mcp/) | 按消费日期估算境外差旅费用 | 已启用，使用参考汇率 |
| [天气预报](https://mcp.meteosource.com/) | 查看出差目的地天气和空气质量 | 管理员配置 Meteosource 的 `X-API-Key` 请求头后启用 |
| [飞书云文档](https://open.feishu.cn/document/mcp_open_tools/end-user-use-remote-mcp-server) | 找制度、整理会议记录 | 配置 OAuth 并启用后由员工连接个人账号 |
| [Todoist 待办](https://www.todoist.com/help/todoist/todoist-and-ai/connect-todoist-to-an-ai-assistant-xMSzFfHng) | 跟进会议行动项和截止日期 | 配置 OAuth 并启用后由员工连接个人账号 |

## 卸载说明

- 停用相关通道和定时任务，卸载依赖本插件的配套插件后再卸载 AI Buddy
- 删除 `backend/core/conf.py` 中的 AI Buddy 配置声明，清理 `backend/.env` 中的对应环境变量，重启后端
- 清理配套前端与客户端集成，按保留需求处理存储数据和远程执行服务

## 联系方式

- 作者：`wu-clan`
- 反馈方式：提交 Issue 或 PR
