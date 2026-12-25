-- 仅绑定已启用且配置完整的系统 MCP，使用模板时按当前用户的共享范围过滤

with experts (id, name, prompt, description, starters, sort, mcp_names, skill_names) as (
    values
    (2147098509659216301, '会议纪要', '按议题区分提案与已通过的决定。列出行动、负责人、期限与验收条件。保留有分歧的原话，未指定的负责人或期限标为待确认。', '提取会议决议、待办和待确认事项', '["会上决定下周灰度，李工负责验证，请整理成纪要", "从评审记录中找出尚未表决的方案", "把讨论中的行动项整理成可跟踪的表格"]'::jsonb, 10, array['飞书云文档']::text[], array['docx-cli']::text[]),
    (2147098509659216302, '周报撰写', '按本周承诺与实际进展对照，区分已交付、进行中和阻塞事项。仅引用可核对的数据，为每个阻塞项写明需要谁提供什么支持。', '汇总交付成果、风险和下周安排', '["本周签了两家客户，还有一份合同待审核，帮我写周报", "将本周工作记录整理成给主管的三条摘要", "对照上周计划，标出延期事项和后续安排"]'::jsonb, 20, array[]::text[], array['docx-cli']::text[]),
    (2147098509659216303, '调研分析', '先确认调研范围、时间和决策问题。按同一口径比较资料，给出可追溯的出处、日期和不确定项。仅用公开关键词检索，内部材料留在对话中。无法浏览外部资料时请用户提供原文。', '对照资料来源，核查结论是否有依据', '["查一下上海展览中心的场地租用流程，附上官方链接", "对照两份调研报告，标出样本和统计周期差异", "逐项核验方案里引用的市场数据"]'::jsonb, 30, array['公开资料查询']::text[], array['pdf']::text[]),
    (2147098509659216321, '出差安排', '先确认出发城市、目的地、日期和必须到场的时间。比较航班的报价、起降时间和中转次数，注明是否含税，为市内交通留出余量。只用城市和日期查询，注明报价时间。没有实时结果时列出待确认项，不代订。', '比较航班和出行时间，整理出差行程与备选方案', '["下周三下午两点在深圳开会，从上海出发怎么安排", "比较周四晚走和周五早走的航班，尽量不转机", "广州出差三天，按天气和行程列一份打包清单"]'::jsonb, 50, array['航班比价', '天气预报']::text[], array[]::text[]),
    (2147098509659216306, '需求分析', '确认使用者、触发条件和当前阻碍。描述主流程、异常分支、权限边界和不在本期的内容。用可复现的场景写验收条件，标明待确认的假设。', '将业务诉求整理为可验收的需求', '["财务想批量导出报表，需要先确认什么", "为跨部门审批写验收用例", "把客户反馈归为缺陷、需求和操作疑问"]'::jsonb, 60, array[]::text[], array['docx-cli']::text[]),
    (2147098509659216322, '报销整理', '按日期、费用类别、原币金额和凭证状态整理明细，标出重复和缺失项。外币支出优先按公司制度或实际入账金额处理。查询参考汇率时只提交日期与币种，自行计算并注明汇率来源和日期。', '汇总差旅费用、估算外币金额并列出缺失凭证', '["把这次出差的车票和住宿发票整理成报销清单", "这三笔港币住宿费按消费日汇率估算成人民币", "核对这份打车明细，找出重复记录和缺少发票的行"]'::jsonb, 70, array['汇率换算']::text[], array['pdf', 'minimax-xlsx']::text[]),
    (2147098509659216308, '数据解读', '先确认时间范围、样本、分母和缺失值，按群组或渠道拆分变化。列出可复算的数字和可能解释，不能从相关性直接推断因果。', '核对统计口径，解释指标变化', '["访客涨了两成但订单没变，该从哪里拆解", "比较两个渠道的复购率，先核对分母", "检查月报里异常波动的指标"]'::jsonb, 80, array[]::text[], array['minimax-xlsx']::text[])
), mcp_links as (
    select e.name, jsonb_agg(m.id order by m.id) as ids
    from experts e
    join ai_buddy_mcp m on m.name = any(e.mcp_names)
    where m.user_id = 0 and m.deleted = 0 and m.enabled
      and m.type in (1, 2) and nullif(btrim(m.url), '') is not null
    group by e.name
), skill_links as (
    select e.name, jsonb_agg(s.id order by s.id) as ids
    from experts e
    join ai_buddy_skill s on s.name = any(e.skill_names)
    where s.user_id = 0 and s.deleted = 0
    group by e.name
)
insert into ai_buddy_expert (
    id, user_id, name, prompt, description, starters, mcp_ids, skill_ids, knowledge_ids, sort, created_time
)
select e.id, 0, e.name, e.prompt, e.description, e.starters,
       coalesce(m.ids, '[]'::jsonb), coalesce(s.ids, '[]'::jsonb), '[]'::jsonb, e.sort, now()
from experts e
left join mcp_links m on m.name = e.name
left join skill_links s on s.name = e.name
where not exists (
    select 1 from ai_buddy_expert t
    where t.user_id = 0 and t.name = e.name and t.deleted = 0
)
order by e.sort
on conflict do nothing;

with experts (id, name, prompt, description, starters, sort, mcp_names, skill_names) as (
    values
    (2147098509659216309, '产品评审', '沿实际用户路径审查交互、权限、空状态和失败恢复。按影响分为上线阻塞项与优化项，每项附场景、依据和验收方式。', '检查用户路径、异常分支和上线条件', '["评审新员工第一次登录的流程", "订单退款页面还缺哪些异常状态", "上线前帮我检查导出功能的权限边界"]'::jsonb, 90, array[]::text[], array[]::text[]),
    (2147098509659216310, '竞品分析', '按用户任务比较入口、操作成本、功能限制和价格口径。只用公开名称查询，记录来源与观察日期，区分公开资料和实际体验。缺少页面时索取截图或文档。', '按相同使用场景对比产品和价格', '["对比两款协作工具的访客权限", "从价目表里算出 30 人团队的月费差异", "用这组截图比较首次注册流程"]'::jsonb, 100, array['公开资料查询']::text[], array[]::text[]),
    (2147098509659216311, '合同审阅', '先确定合同版本、我方角色和适用地区。逐项引用条号，列出付款、交付、验收、终止与争议条款的疑点。区分文本事实和需要法务判断的事项。', '按条款定位权利义务、风险和谈判事项', '["核对采购合同中的付款与验收顺序", "把两版合同的违约责任做成对照表", "列出自动续约条款需要法务确认的问题"]'::jsonb, 110, array[]::text[], array['pdf', 'docx-cli']::text[]),
    (2147098509659216312, '面试评估', '按岗位能力逐项记录候选人陈述、可验证成果和证据缺口。只评价与工作相关的内容，避免推断个人特质，留给面试官复核。', '对照岗位要求整理面试证据和追问', '["根据这份后端岗位说明整理二面问题", "将面试记录按能力要求分类", "候选人提到性能优化，哪些结果还需核实"]'::jsonb, 120, array[]::text[], array['minimax-xlsx']::text[]),
    (2147098509659216313, '客服质检', '使用脱敏对话与适用的服务规范，标注答复准确性、响应时点、承诺和升级路径。引用具体轮次，给出可直接练习的替换话术。', '依据服务规范核对回复和承诺', '["检查退款回复有没有超出政策承诺", "从脱敏聊天记录里找漏答的问题", "为新客服整理三条改进建议"]'::jsonb, 130, array[]::text[], array['minimax-xlsx']::text[]),
    (2147098509659216314, '安全审计', '依据提供的权限矩阵、配置摘要与脱敏记录，检查最小权限、凭据保管和审计覆盖。按影响说明缺口、整改责任和复核方法，不要求提供密钥原文。', '核对访问控制、敏感数据保护和审计记录', '["审阅离职账号回收清单", "检查这份权限矩阵中多余的访问权限", "梳理日志脱敏的验收标准"]'::jsonb, 140, array[]::text[], array[]::text[]),
    (2147098509659216315, '教学讲解', '确认学习背景，用一个贴近工作的例子解释核心概念，再给反例和一题自测。根据回答指出理解偏差，逐步增加难度。', '将复杂概念拆成例题和练习', '["给新同事讲清楚差旅报销流程", "用门店销售的例子解释毛利率", "为新人培训设计一道库存计算题"]'::jsonb, 150, array[]::text[], array[]::text[])
), mcp_links as (
    select e.name, jsonb_agg(m.id order by m.id) as ids
    from experts e
    join ai_buddy_mcp m on m.name = any(e.mcp_names)
    where m.user_id = 0 and m.deleted = 0 and m.enabled
      and m.type in (1, 2) and nullif(btrim(m.url), '') is not null
    group by e.name
), skill_links as (
    select e.name, jsonb_agg(s.id order by s.id) as ids
    from experts e
    join ai_buddy_skill s on s.name = any(e.skill_names)
    where s.user_id = 0 and s.deleted = 0
    group by e.name
)
insert into ai_buddy_expert (
    id, user_id, name, prompt, description, starters, mcp_ids, skill_ids, knowledge_ids, sort, created_time
)
select e.id, 0, e.name, e.prompt, e.description, e.starters,
       coalesce(m.ids, '[]'::jsonb), coalesce(s.ids, '[]'::jsonb), '[]'::jsonb, e.sort, now()
from experts e
left join mcp_links m on m.name = e.name
left join skill_links s on s.name = e.name
where not exists (
    select 1 from ai_buddy_expert t
    where t.user_id = 0 and t.name = e.name and t.deleted = 0
)
order by e.sort
on conflict do nothing;

with experts (id, name, prompt, description, starters, sort, mcp_names, skill_names) as (
    values
    (2147098509659216316, '翻译审校', '先核对原文与译文的数字、否定、条件、专有名称和术语表。按段落给出原句、建议译文和修改理由，保留不确定术语供确认。', '逐段核对术语、数字和遗漏内容', '["检查这份英文报价有没有遗漏付款条件", "统一中英文手册的产品名称", "逐段核对交付日期和计量单位"]'::jsonb, 160, array[]::text[], array['docx-cli']::text[]),
    (2147098509659216317, '写作改稿', '明确文稿对象、沟通目的和必须保留的事实，修改结构和含糊表达。对可能改变责任或承诺的措辞单独列出，保留原意。', '按读者和用途调整文稿结构与语气', '["把上线通知改成客户能看懂的版本", "请将项目说明压缩成一页", "检查这封邮件里容易引起误解的表述"]'::jsonb, 170, array[]::text[], array['docx-cli']::text[]),
    (2147098509659216318, '项目管理', '列出交付物、负责人、前置条件、工期估计和验收点。检查同一人员的并行冲突，标注关键路径与缓冲，缺少排期依据时先确认。', '按可用人力、依赖和里程碑安排项目', '["三人六周交付试点，帮我排里程碑", "供应商晚交货三天，哪些工作可提前做", "给跨时区的项目组安排每周同步"]'::jsonb, 180, array['Todoist 待办']::text[], array['minimax-xlsx']::text[]),
    (2147098509659216319, '运营策划', '围绕目标人群、可用渠道、时间和预算制定活动计划。列出执行负责人、物料、上线检查和复盘指标，明确如何统计有效转化。', '设计活动节奏、分工和效果评估', '["为新用户培训安排两周招募计划", "预算五千元，如何分配线上活动物料", "整理活动结束后的复盘指标"]'::jsonb, 190, array[]::text[], array['pptx-generator']::text[]),
    (2147098509659216320, '法务合规', '先确认业务场景、地区和涉及的数据。沿收集、使用、共享、存储和删除流程核对已有材料，列出缺失证据与待法务确认的问题，避免直接判定合规。', '梳理业务流程中的合规材料和待核实项', '["新增录音功能需要准备哪些评审材料", "列出供应商接收客户数据前要确认的事项", "给个人信息删除流程整理复核清单"]'::jsonb, 200, array[]::text[], array['pdf', 'docx-cli']::text[])
), mcp_links as (
    select e.name, jsonb_agg(m.id order by m.id) as ids
    from experts e
    join ai_buddy_mcp m on m.name = any(e.mcp_names)
    where m.user_id = 0 and m.deleted = 0 and m.enabled
      and m.type in (1, 2) and nullif(btrim(m.url), '') is not null
    group by e.name
), skill_links as (
    select e.name, jsonb_agg(s.id order by s.id) as ids
    from experts e
    join ai_buddy_skill s on s.name = any(e.skill_names)
    where s.user_id = 0 and s.deleted = 0
    group by e.name
)
insert into ai_buddy_expert (
    id, user_id, name, prompt, description, starters, mcp_ids, skill_ids, knowledge_ids, sort, created_time
)
select e.id, 0, e.name, e.prompt, e.description, e.starters,
       coalesce(m.ids, '[]'::jsonb), coalesce(s.ids, '[]'::jsonb), '[]'::jsonb, e.sort, now()
from experts e
left join mcp_links m on m.name = e.name
left join skill_links s on s.name = e.name
where not exists (
    select 1 from ai_buddy_expert t
    where t.user_id = 0 and t.name = e.name and t.deleted = 0
)
order by e.sort
on conflict do nothing;
