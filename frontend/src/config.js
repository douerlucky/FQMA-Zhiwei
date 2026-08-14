export default {
  DEPLOYMENT_MODE: import.meta.env.VITE_FQMA_DEPLOYMENT_MODE || 'auto',
  // 本地 Vite proxy 转发 /api → 本地 Python 后端 9098。
  API_BASE_URL: import.meta.env.VITE_API_BASE_URL || '/api',
  SOCKET_BASE_URL: import.meta.env.VITE_SOCKET_BASE_URL || '',
  LOCAL_QUERY_WORKSPACE_URL:
    import.meta.env.VITE_LOCAL_QUERY_WORKSPACE_URL || 'http://127.0.0.1:9097/',

  // 产品名称的唯一来源：页面标题、登录页和查询工作台均从这里读取，避免中英文表述漂移。
  APP_NAME_EN: 'FQMA',
  APP_NAME_ZH: '知微见著',
  APP_TITLE_ZH: '基于肠道微生物领域知识的多源异构数据联邦查询与管理多智能体',
  APP_TITLE_EN: 'An Ontology-based Federated Query Multi-Agent Framework',
  APP_VERSION: '1.0.0',

  DEFAULT_DATASET: 'GMQA',

  // GMQA 全量实验结果只在管理侧展示，和随查询日志变化的实时审计指标分开。
  BENCHMARK_RESULTS: {
    GMQA: {
      metric: '联合查询完全正确率',
      correct: 328,
      total: 364,
      accuracy: 90.1,
      noOntologyAccuracy: 48.1,
      baselineAccuracy: 73.7,
      maxRepairIterations: 2
    }
  },

  DATASETS: {
    GMQA: {
      label: 'GMQA',
      adminLabel: 'GMQA 领域',
      shortLabel: '肠道微生物问答',
      backendDataset: 'GMQA',
      questionSet: '/GMQA.json',
      visibleInUser: true,
      visibleInAdmin: true,
      domain: '肠道微生物联邦问答',
      description: '面向肠道微生物、宿主基因、代谢物与 KEGG 通路关系的联邦问答数据集。',
      heroTitle: '探索肠道微生物、基因与通路之间的关系',
      heroDescription:
        '面向生猪饲养效率，以及人类和小鼠的饮食、疾病、药物影响等研究场景，联邦关联肠道微生物、宿主基因与 KEGG 代谢通路，生成可执行的跨库查询。',
      accent: '#3d7dff',
      accentSoft: '#eef5ff',
      icon: 'GM',
      iconAsset: '/dataset-gmqa.svg',
      // 每条都是接近日常对话的完整复杂问句；不预写子步骤，依赖子任务由后端规划器动态生成。
      examples: [
        {
          title: '生酮饮食干预',
          tag: '饮食干预',
          text: '我正在关注生酮饮食（ketogenic diet）对人类肠道菌群的影响，想请你帮我分析其中丰度升高的菌群是否存在相应的宿主抑制调控，并梳理这些调控基因所涉及的代谢通路。'
        },
        {
          title: '拟杆菌关联分析',
          tag: '生猪饲养效率',
          text: '我正在研究生猪饲养效率相关的肠道微生态变化，想了解拟杆菌（Bacteroides）是否与饲养效率显著相关；若相关，哪些宿主基因会降低其丰度，这些基因分别参与哪些 KEGG 代谢通路？'
        },
        {
          title: '特定菌群验证',
          tag: '微生物',
          text: '我正在分析生猪饲养效率相关的菌群变化，想进一步了解脱硫弧菌科（Desulfovibrionaceae）是否具有显著关联，以及宿主对它的调控可能涉及哪些基因和代谢通路。'
        },
        {
          title: '急性胰腺炎菌群调控',
          tag: '疾病关联',
          text: '我正在梳理急性胰腺炎（acute pancreatitis）相关的肠道微生态变化，想了解其中丰度升高的菌群能否通过宿主基因表达被抑制，以及这一调控过程可能涉及哪些关键代谢通路。'
        }
      ]
    },
    RODI: {
      label: 'RODI',
      adminLabel: 'RODI 领域',
      shortLabel: '学术会议问答',
      backendDataset: 'RODI',
      visibleInUser: true,
      visibleInAdmin: true,
      domain: '学术会议联邦问答',
      description: '面向学术会议、论文、作者、评审和委员会关系的异构数据库联邦问答数据集。',
      heroTitle: '查询论文、作者、会议与评审之间的联邦关系',
      heroDescription:
        '支持关系数据库与图数据库协同查询，例如先从图数据库定位实体关系，再到关系数据库补充论文摘要、邮箱、标题和评审信息。',
      accent: '#20b486',
      accentSoft: '#eafaf4',
      icon: 'RD',
      iconAsset: '/dataset-rodi.svg',
      questionSets: [
        { key: 'RODI_CROSS_2', label: '跨 2 数据库', count: 104 },
        { key: 'RODI_CROSS_3', label: '跨 3 数据库', count: 123 }
      ],
      examples: [
        {
          title: '作者论文追踪',
          tag: '作者',
          text: '查询作者 ID 3 撰写的前 10 篇论文，并返回这些论文的摘要、标题和投稿会议 ID。'
        },
        {
          title: '委员会成员信息',
          tag: '委员会',
          text: '查询委员会 ID 1000 的全部成员，并返回成员 ID、邮箱、名字和姓氏。'
        },
        {
          title: '论文评审与作者数',
          tag: '评审',
          text: '查询人员 ID 3 撰写的全部论文，并返回论文评审意见及每篇论文的作者数量。'
        },
        {
          title: '会议投稿分析',
          tag: '会议',
          text: '查询投稿至会议 ID 7 的论文，并返回评审意见、论文标题和对应会议 ID。'
        }
      ]
    },
    RODI_CROSS_2: {
      label: 'RODI-C · 跨 2 数据库',
      adminLabel: 'RODI-C · 跨 2 数据库',
      shortLabel: 'RODI-C · 跨 2 数据库',
      backendDataset: 'RODI',
      questionSet: '/RODI-C-cross-2-database.json',
      questionCount: 104,
      databaseScope: '跨 2 数据库',
      parentDomain: 'RODI',
      visibleInUser: false,
      visibleInAdmin: false,
      domain: '学术会议跨 2 数据库联邦问答',
      description: 'RODI-C 跨 2 数据库问答集：围绕会议、论文、作者与委员会关系进行跨库检索。',
      heroTitle: '跨 2 数据库查询学术会议知识',
      heroDescription: '支持 RODI-C 在两个异构数据库之间的依赖查询、结果传递与统一回答。',
      accent: '#20b486',
      accentSoft: '#eafaf4',
      icon: 'RD',
      iconAsset: '/dataset-rodi.svg',
      examples: [
        {
          title: '委员会成员邮箱',
          tag: '跨 2 数据库',
          text: '查询 YSWC 2015 程序委员会的全部成员，并返回他们的邮箱与姓名。'
        },
        {
          title: '作者论文信息',
          tag: '作者',
          text: '查询某位作者撰写的论文，再从第二个数据库补充对应摘要或标题。'
        }
      ]
    },
    RODI_CROSS_3: {
      label: 'RODI-C · 跨 3 数据库',
      adminLabel: 'RODI-C · 跨 3 数据库',
      shortLabel: 'RODI-C · 跨 3 数据库',
      backendDataset: 'RODI',
      questionSet: '/RODI-C-cross-3-database.json',
      questionCount: 123,
      databaseScope: '跨 3 数据库',
      parentDomain: 'RODI',
      visibleInUser: false,
      visibleInAdmin: false,
      domain: '学术会议跨 3 数据库联邦问答',
      description: 'RODI-C 跨 3 数据库问答集：沿着实体依赖链联合查询论文、作者、会议、评审与摘要。',
      heroTitle: '跨 3 数据库追踪论文与会议关系',
      heroDescription: '支持 RODI-C 在三个异构数据库之间的任务分解、查询路由和结果聚合。',
      accent: '#168f94',
      accentSoft: '#e9f8f8',
      icon: 'RD',
      iconAsset: '/dataset-rodi.svg',
      examples: [
        {
          title: '作者论文追踪',
          tag: '跨 3 数据库',
          text: '查询人员 ID 3 撰写的前 10 篇论文，再跨库补充摘要、标题和投稿会议 ID。'
        },
        {
          title: '评审关联分析',
          tag: '评审',
          text: '查询目标论文，并按依赖关系继续检索评审意见与作者信息。'
        }
      ]
    }
  },

  ABOUT_PROJECT: {
    title: '项目介绍和快速开始',
    developers: `作者：薛飞阳、左朝颖、王宏宇、王继文、刘轩\n导师：王颖、冯在文`,
    intro: '知微见著：基于肠道微生物领域知识的多源异构数据联邦查询与管理多智能体（FQMA）以领域本体和虚拟知识图谱作为统一语义层，将 MySQL、PostgreSQL、Neo4j 等底层数据源映射到一致的概念、属性和关系之上。用户输入自然语言问题后，系统基于 LangGraph 编排多个智能体完成问题分解、本体感知 SPARQL 生成、语义检查与修复、数据库路由、查询转换、跨库执行和结果聚合。',
    problems: '解决数据孤岛、语义无法共享，以及多源异构数据联合查询效率低、精度低的问题。',
    innovations: '系统的主要创新点在于：第一，引入肠道微生物领域本体作为统一语义层，屏蔽底层异构数据库结构差异；第二，面向传统LLM直接生成查询容易出现谓词、类型和关系幻觉的问题，构建本体约束下的SPARQL生成流程；第三，提出基于六条一阶逻辑谓词规则和大模型协同判断的本体语义修复算法，提升查询正确率；第四，基于LangGraph构建查询规划生成、语义修复、查询路由适配、结果聚合等多智能体协作流程；第五，构建GMQA肠道微生物问答数据集，用于验证多源异构数据联邦查询能力。',
    databases: '系统涉及三个数据库：Neo4j用于图结构关系存储，MySQL用于微生物-表型基因关联数据，PostgreSQL用于基因KEGG代谢通路知识。',
    datasetSources: '数据集构造基于三个核心数据源构建。MySQL由GutMDisorder、GutMGene构建，提供微生物-表型和微生物-基因关联数据，Neo4j的PGMKG包含猪肠道微生物与饲养效率关系数据，PostgreSQL的KEGG则提供基因-代谢通路知识库。',
    qaCategories: '问题回答对分为两大类。第一大类为人、小鼠肠道微生物影响研究，包括疾病影响、食物影响和药物影响，第二大类为猪肠道微生物与饲养效率研究，主要关注与饲料转化率相关的微生物物种及调控基因。',
    qaStats: [
      {
        category: '生猪饲养效率分析（Swine feeding efficiency）',
        questions: 99,
        subQueries: 297,
        meanRows: 6.32,
        rowRange: '1-36'
      },
      {
        category: '疾病影响分析：人类/小鼠（Disease effects, human / murine）',
        questions: 96,
        subQueries: 288,
        meanRows: 14.66,
        rowRange: '1-154'
      },
      {
        category: '饮食影响分析：人类/小鼠（Food effects, human / murine）',
        questions: 120,
        subQueries: 360,
        meanRows: 13.06,
        rowRange: '1-143'
      },
      {
        category: '药物影响分析：人类/小鼠（Drug effects, human / murine）',
        questions: 49,
        subQueries: 147,
        meanRows: 9.41,
        rowRange: '1-66'
      },
      {
        category: '总计（Total）',
        questions: 364,
        subQueries: 1092,
        meanRows: 11.06,
        rowRange: '1-154'
      }
    ],
    qaDetails: [
      {
        category: '疾病影响分析：人类/小鼠（Disease effects, human / murine）',
        qty: 96,
        query: '在疾病状态下，哪些人类或小鼠肠道微生物的丰度会发生显著变化？这些变化可能关联哪些宿主基因表达及其代谢通路？',
        sources: 'GutMDisorder, GutMGene, KEGG'
      },
      {
        category: '饮食影响分析：人类/小鼠（Food effects, human / murine）',
        qty: 120,
        query: '某种饮食干预后，哪些肠道微生物丰度会升高或降低？哪些宿主基因可能调节这些微生物，并通过哪些代谢通路发挥作用？',
        sources: 'GutMDisorder, GutMGene, KEGG'
      },
      {
        category: '药物影响分析：人类/小鼠（Drug effects, human / murine）',
        qty: 49,
        query: '药物干预会使哪些肠道微生物丰度发生改变？这些微生物变化可能由哪些宿主基因促进或抑制，并涉及哪些代谢通路？',
        sources: 'GutMDisorder, GutMGene, KEGG'
      },
      {
        category: '生猪饲养效率分析（Swine feeding efficiency）',
        qty: 99,
        query: '哪些肠道微生物与生猪饲养效率或饲料转化率显著相关？这些微生物可能受哪些宿主基因调控，并关联哪些代谢通路？',
        sources: 'PGMKG, GutMGene, KEGG'
      }
    ]
  },

  MAX_QUERY_LENGTH: 1000,
  // 直连 9097 的生产代理预算为 600s。前端保留 300s 上限，
  // 可覆盖冷启动/多库查询，又不会在断网时永久锁住界面。
  QUERY_TIMEOUT: 300000,

  THEME: {
    primaryColor: '#3d7dff',
    secondaryColor: '#eef5ff',
    errorColor: '#b42318',
    successColor: '#18b879'
  }
}
