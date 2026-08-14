<template>
  <RouterView v-if="$route.meta.public" />
  <div
    v-else
    id="app"
    :class="[`theme-${themeMode}`, { 'sidebar-collapsed': sidebarCollapsed }]"
    :style="datasetAccentStyle"
  >
    <aside class="app-sidebar">
      <button
        class="sidebar-collapse-toggle"
        :class="{ collapsed: sidebarCollapsed }"
        type="button"
        :title="sidebarCollapsed ? '展开侧边栏' : '收起侧边栏'"
        :aria-label="sidebarCollapsed ? '展开侧边栏' : '收起侧边栏'"
        @click="toggleSidebarCollapsed"
      >
        <span>{{ sidebarCollapsed ? "›" : "‹" }}</span>
      </button>
      <div class="brand">
        <div class="brand-mark">
          <img src="/fqma-mark.svg" alt="" />
        </div>
        <div class="brand-copy">
          <strong>{{ appConfig.APP_NAME_ZH }}</strong>
          <span>{{ appConfig.APP_NAME_EN }}</span>
        </div>
      </div>
      <div class="sidebar-actions">
        <RouterLink to="/about" :class="{ active: $route.name === 'about' }">项目介绍和快速开始</RouterLink>
      </div>

      <!-- 管理员侧是资产文件树：先选应用领域，再进入其中的本体、数据源、规则和问答对。 -->
      <nav v-if="isAdmin" class="workspace-nav admin-filetree" aria-label="管理员资产导航">
        <RouterLink
          to="/admin/dashboard"
          class="admin-overview-link"
          :class="{ active: $route.name === 'admin-dashboard' }"
          title="管理工作台"
        >
          <span>▦</span> 管理工作台
        </RouterLink>

        <p class="tree-section-label">应用领域</p>
        <section
          v-for="domain in adminDomainFolders"
          :key="domain.key"
          class="tree-folder"
        >
          <button
            type="button"
            class="tree-folder-button"
            :aria-expanded="isAdminFolderExpanded(domain.key)"
            :title="domain.label"
            @click="toggleAdminFolder(domain.key)"
          >
            <span class="tree-caret">{{ isAdminFolderExpanded(domain.key) ? '⌄' : '›' }}</span>
            <span class="tree-folder-icon">▣</span>
            <span class="tree-folder-copy">
              <strong>{{ domain.label }}</strong>
              <small>{{ domain.description }}</small>
            </span>
          </button>
          <div v-show="isAdminFolderExpanded(domain.key)" class="tree-children">
            <RouterLink
              :to="{ path: '/admin/ontology', query: { dataset: domain.backendDataset, domain: domain.key } }"
              class="tree-link"
              :class="{ active: $route.name === 'admin-ontology' && $route.query.domain === domain.key }"
              title="本体"
            ><span>◈</span> 本体</RouterLink>
            <RouterLink
              :to="{ path: '/admin/import', query: { dataset: domain.backendDataset, domain: domain.key } }"
              class="tree-link"
              :class="{ active: $route.name === 'admin-import' && $route.query.domain === domain.key }"
              title="数据导入"
            ><span>⇧</span> 数据导入</RouterLink>
            <RouterLink
              :to="{ path: '/admin/data', query: { dataset: domain.backendDataset, domain: domain.key } }"
              class="tree-link"
              :class="{ active: $route.name === 'admin-data' && $route.query.domain === domain.key }"
              title="数据源"
            ><span>▤</span> 数据源</RouterLink>
            <RouterLink
              :to="{ path: '/admin/mappings', query: { dataset: domain.backendDataset, domain: domain.key } }"
              class="tree-link"
              :class="{ active: $route.name === 'admin-mappings' && $route.query.domain === domain.key }"
              title="智能化映射"
            ><span>⇄</span> 智能化映射</RouterLink>
            <template v-if="domain.questionSets.length">
              <div class="tree-qa-heading"><span>☷</span> 问题回答对</div>
              <RouterLink
                v-for="questionSet in domain.questionSets"
                :key="questionSet.key"
                :to="{ path: '/admin/qa-pairs', query: { dataset: questionSet.key } }"
                class="tree-link tree-qa-link"
                :class="{ active: $route.name === 'admin-qa-pairs' && $route.query.dataset === questionSet.key }"
                :title="`${questionSet.label} 问题回答对`"
              >
                <span>↳</span>
                <b>{{ questionSet.label }}</b>
                <small>{{ questionSet.count }} 条</small>
              </RouterLink>
            </template>
            <RouterLink
              v-else
              :to="{ path: '/admin/qa-pairs', query: { dataset: domain.key } }"
              class="tree-link"
              :class="{ active: $route.name === 'admin-qa-pairs' && $route.query.dataset === domain.key }"
              title="问题回答对"
            ><span>☷</span> 问题回答对</RouterLink>
          </div>
        </section>

        <!-- 系统管理与领域资产无关，始终平铺显示，不使用文件夹展开结构。 -->
        <p class="tree-section-label system-label">系统管理</p>
        <div class="system-links">
          <RouterLink to="/admin/rules" class="tree-link" :class="{ active: $route.name === 'admin-rules' }" title="规则库"><span>⌘</span> 规则库</RouterLink>
          <RouterLink to="/admin/agents" class="tree-link" :class="{ active: $route.name === 'admin-agents' }" title="智能体管理"><span>✦</span> 智能体管理</RouterLink>
          <RouterLink to="/admin/logs" class="tree-link" :class="{ active: $route.name === 'admin-logs' }" title="日志管理"><span>≡</span> 日志管理</RouterLink>
        </div>
      </nav>

      <template v-else>
        <button class="new-chat" type="button" title="新建查询" @click="startNewQuery">
          <span class="new-chat-icon">+</span>
          <span>新建查询</span>
        </button>

        <section class="sidebar-card">
        <div class="section-head">
          <span>应用领域</span>
        </div>
        <div class="dataset-list">
          <button
            v-for="dataset in datasetOptions"
            :key="dataset.key"
            class="dataset-option"
            :class="{ active: currentDataset === dataset.key }"
            type="button"
            @click="changeDataset(dataset.key)"
          >
            <span class="dataset-badge">
              <img :src="dataset.config.iconAsset" :alt="`${dataset.config.label} 图标`" />
            </span>
            <span class="dataset-copy">
              <strong>{{ dataset.config.label }}</strong>
              <small>{{ dataset.config.domain }}</small>
            </span>
          </button>
        </div>
        <p class="dataset-desc">{{ currentDatasetConfig.description }}</p>
        </section>

        <section class="history-area">
        <div class="history-title">
          <span>历史记录</span>
          <button type="button" @click="clearAllHistory">清空</button>
        </div>

        <div v-if="queryHistory.length === 0" class="history-empty">
          <span></span>
          <p>暂无会话记录</p>
          <small>提交查询后会自动保存到本地。</small>
        </div>

        <div v-else class="history-list">
          <button
            v-for="query in queryHistory"
            :key="query.id"
            class="history-item"
            :class="{ active: currentQueryId === query.id }"
            type="button"
            @click="selectQuery(query)"
          >
            <span class="history-dot"></span>
            <span class="history-copy">
              <strong>{{
                truncateText(query.user_message || query.question, 44)
              }}</strong>
              <small
                >{{ query.dataset || appConfig.APP_NAME_EN }} ·
                {{ formatTime(query.timestamp) }}</small
              >
            </span>
            <span class="delete-query" @click.stop="deleteQuery(query.id)"
              >×</span
            >
          </button>
        </div>
        </section>
      </template>

      <button class="theme-toggle" type="button" @click="toggleTheme">
        <span>{{ themeMode === "light" ? "深色模式" : "浅色模式" }}</span>
        <span class="theme-toggle-track">
          <span class="theme-toggle-thumb"></span>
        </span>
      </button>

      <div class="user-bar">
        <span
          class="user-badge"
          :title="isAdmin ? '管理员身份' : '普通用户身份'"
          :aria-label="isAdmin ? '管理员身份' : '普通用户身份'"
        >
          <!-- 身份用语义图标表达，避免用户名首字母在不同账号下显得像临时占位。 -->
          <svg v-if="isAdmin" viewBox="0 0 24 24" aria-hidden="true">
            <path d="M12 2 4.5 5.4V11c0 5.1 3.2 9.8 7.5 11 4.3-1.2 7.5-5.9 7.5-11V5.4L12 2Z" />
            <path d="m8.7 12.1 2.1 2.1 4.6-4.7" />
          </svg>
          <svg v-else viewBox="0 0 24 24" aria-hidden="true">
            <circle cx="12" cy="8" r="3.4" />
            <path d="M5.2 21c.7-3.8 3.2-5.8 6.8-5.8s6.1 2 6.8 5.8" />
          </svg>
        </span>
        <span class="user-copy">
          <strong>{{ username }}</strong>
          <small>{{ isAdmin ? "管理员" : "普通用户" }}</small>
        </span>
        <button
          v-if="canSwitchRole"
          type="button"
          class="switch-button"
          :title="isAdmin ? '切换到普通用户态' : '切换到管理员态'"
          @click="switchRole"
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M7 7h10m0 0-3-3m3 3-3 3M17 17H7m0 0 3 3m-3-3 3-3" />
          </svg>
          切换
        </button>
        <button
          type="button"
          class="logout-button"
          title="退出登录"
          @click="logout"
        >
          退出
        </button>
      </div>
    </aside>

    <main class="app-main">
      <!-- 桌面端校徽位于内容背景层，不占用页面宽度，也不会拦截任何操作。 -->
      <img
        v-if="$route.name !== 'admin-dashboard'"
        class="page-emblem-corner"
        src="/hzau-emblem.svg"
        alt="华中农业大学校徽"
      />
      <!-- 所有内部页面共用的手机页头：管理员和普通用户均可从左侧菜单进入完整功能。 -->
      <header class="mobile-global-toolbar">
        <div class="mobile-toolbar-leading">
          <RouterLink
            class="mobile-brand-link"
            :to="isAdmin ? '/admin/dashboard' : '/user/query'"
            @click="closeMobileMenu"
          >
            <img src="/fqma-mark.svg" alt="知微见著" />
            <span>
              <strong>知微见著</strong>
              <small>FQMA</small>
            </span>
          </RouterLink>
          <button
            class="mobile-navigation-trigger"
            type="button"
            :aria-expanded="mobileMenuOpen"
            aria-controls="mobile-query-navigation"
            :title="isAdmin ? '打开管理员菜单' : '打开查询菜单'"
            @click="toggleMobileMenu"
          >
            <span aria-hidden="true">☰</span>
            <span>菜单</span>
          </button>
        </div>
        <div class="mobile-toolbar-trailing">
          <button
            v-if="!isAdmin"
            class="mobile-new-query-button"
            type="button"
            title="新建查询"
            @click="startNewQuery"
          >
            <span aria-hidden="true">＋</span><span>新建</span>
          </button>
          <img
            class="mobile-header-emblem"
            src="/hzau-emblem.svg"
            alt="华中农业大学校徽"
          />
        </div>
      </header>
      <button
        v-if="shouldShowBackButton"
        class="page-back"
        type="button"
        @click="returnToPreviousPage"
      >
        <span aria-hidden="true">←</span> 返回上一级
      </button>
      <header
        v-if="isQueryWorkspace"
        class="topbar"
        :class="{ empty: queryRuntimeGuard.allowed }"
      >
        <section
          v-if="!queryRuntimeGuard.allowed"
          class="local-runtime-guard"
          role="alert"
        >
          <div>
            <strong>查询运行边界校验未通过，查询提交已被阻止</strong>
            <p>{{ queryRuntimeGuard.message }}</p>
          </div>
          <a
            v-if="queryRuntimeGuard.showLocalRecoveryLink"
            :href="queryRuntimeGuard.localWorkspaceUrl"
          >打开本地工作台</a>
        </section>
      </header>

      <Transition name="mobile-nav">
        <div
          v-if="mobileMenuOpen"
          class="mobile-nav-overlay"
          @click.self="closeMobileMenu"
        >
          <aside
            id="mobile-query-navigation"
            class="mobile-nav-drawer"
            role="dialog"
            aria-modal="true"
            :aria-label="isAdmin ? '管理员菜单' : '查询导航'"
          >
            <header class="mobile-nav-header">
              <div class="mobile-nav-brand">
                <img src="/fqma-mark.svg" alt="" />
                <div>
                  <strong>{{ isAdmin ? "管理员菜单" : "查询导航" }}</strong>
                  <small>{{ isAdmin ? '管理员工作台' : `${currentDatasetConfig.label} · ${currentDatasetConfig.domain}` }}</small>
                </div>
              </div>
              <button
                class="mobile-nav-close"
                type="button"
                title="关闭导航"
                aria-label="关闭导航"
                @click="closeMobileMenu"
              >×</button>
            </header>

            <div class="mobile-nav-scroll">
              <template v-if="isAdmin">
                <nav class="mobile-nav-primary" aria-label="移动端管理员导航">
                  <RouterLink to="/admin/dashboard" @click="closeMobileMenu">
                    <span aria-hidden="true">▦</span>
                    <div>
                      <strong>管理工作台</strong>
                      <small>查看知识库构建与数据资产</small>
                    </div>
                  </RouterLink>
                  <RouterLink to="/about" @click="closeMobileMenu">
                    <span aria-hidden="true">◈</span>
                    <div>
                      <strong>项目介绍和快速开始</strong>
                      <small>查看系统介绍与演示指引</small>
                    </div>
                  </RouterLink>
                </nav>

                <section
                  v-for="domain in adminDomainFolders"
                  :key="domain.key"
                  class="mobile-nav-section"
                >
                  <div class="mobile-nav-section-title">
                    <span>{{ domain.label }}</span>
                    <small>{{ domain.description }}</small>
                  </div>
                  <div class="mobile-admin-link-list">
                    <RouterLink
                      :to="{ path: '/admin/ontology', query: { dataset: domain.backendDataset, domain: domain.key } }"
                      @click="closeMobileMenu"
                    ><span>◈</span>本体</RouterLink>
                    <RouterLink
                      :to="{ path: '/admin/import', query: { dataset: domain.backendDataset, domain: domain.key } }"
                      @click="closeMobileMenu"
                    ><span>⇧</span>数据导入</RouterLink>
                    <RouterLink
                      :to="{ path: '/admin/data', query: { dataset: domain.backendDataset, domain: domain.key } }"
                      @click="closeMobileMenu"
                    ><span>▤</span>数据源</RouterLink>
                    <RouterLink
                      :to="{ path: '/admin/mappings', query: { dataset: domain.backendDataset, domain: domain.key } }"
                      @click="closeMobileMenu"
                    ><span>⇄</span>智能化映射</RouterLink>
                    <RouterLink
                      :to="{ path: '/admin/qa-pairs', query: { dataset: domain.questionSets.length ? domain.questionSets[0].key : domain.key } }"
                      @click="closeMobileMenu"
                    ><span>☷</span>问题回答对</RouterLink>
                  </div>
                </section>

                <section class="mobile-nav-section">
                  <div class="mobile-nav-section-title">
                    <span>系统管理</span>
                    <small>全局服务配置</small>
                  </div>
                  <div class="mobile-admin-link-list">
                    <RouterLink to="/admin/rules" @click="closeMobileMenu"><span>⌘</span>规则库</RouterLink>
                    <RouterLink to="/admin/agents" @click="closeMobileMenu"><span>✦</span>智能体管理</RouterLink>
                    <RouterLink to="/admin/logs" @click="closeMobileMenu"><span>≡</span>日志管理</RouterLink>
                  </div>
                </section>
              </template>

              <template v-else>
                <nav class="mobile-nav-primary" aria-label="移动端用户导航">
                  <RouterLink to="/about" @click="closeMobileMenu">
                    <span aria-hidden="true">◈</span>
                    <div>
                      <strong>项目介绍和快速开始</strong>
                      <small>查看系统介绍与演示指引</small>
                    </div>
                  </RouterLink>
                  <button type="button" @click="startMobileNewQuery">
                    <span aria-hidden="true">＋</span>
                    <div>
                      <strong>新建查询</strong>
                      <small>返回空白查询工作台</small>
                    </div>
                  </button>
                </nav>

                <section class="mobile-nav-section">
                  <div class="mobile-nav-section-title">
                    <span>应用领域</span>
                    <small>切换数据集与查询服务</small>
                  </div>
                  <div class="mobile-dataset-list">
                    <button
                      v-for="dataset in datasetOptions"
                      :key="dataset.key"
                      :class="{ active: currentDataset === dataset.key }"
                      type="button"
                      @click="changeDatasetFromMobile(dataset.key)"
                    >
                      <img :src="dataset.config.iconAsset" :alt="`${dataset.config.label} 图标`" />
                      <span>
                        <strong>{{ dataset.config.label }}</strong>
                        <small>{{ dataset.config.domain }}</small>
                      </span>
                      <b v-if="currentDataset === dataset.key">当前</b>
                    </button>
                  </div>
                </section>

                <section class="mobile-nav-section mobile-history-section">
                  <div class="mobile-nav-section-title mobile-history-title">
                    <span>历史会话</span>
                    <button
                      v-if="queryHistory.length"
                      type="button"
                      @click="clearAllHistory"
                    >清空</button>
                  </div>
                  <div v-if="queryHistory.length === 0" class="mobile-history-empty">
                    暂无历史会话；提交查询后会自动保存在本机。
                  </div>
                  <div v-else class="mobile-history-list">
                    <button
                      v-for="query in queryHistory"
                      :key="query.id"
                      class="mobile-history-item"
                      :class="{ active: currentQueryId === query.id }"
                      type="button"
                      @click="selectMobileHistory(query)"
                    >
                      <span class="mobile-history-dot"></span>
                      <span>
                        <strong>{{ truncateText(query.user_message || query.question, 54) }}</strong>
                        <small>{{ query.dataset || appConfig.APP_NAME_EN }} · {{ formatTime(query.timestamp) }}</small>
                      </span>
                    </button>
                  </div>
                </section>
              </template>
            </div>

            <footer class="mobile-nav-account">
              <button class="mobile-theme-button" type="button" @click="toggleTheme">
                <span>{{ themeMode === "light" ? "切换深色模式" : "切换浅色模式" }}</span>
                <span aria-hidden="true">◐</span>
              </button>
              <div class="mobile-user-summary">
                <span class="user-badge" :title="isAdmin ? '管理员身份' : '普通用户身份'">
                  <svg v-if="isAdmin" viewBox="0 0 24 24" aria-hidden="true">
                    <path d="M12 2 4.5 5.4V11c0 5.1 3.2 9.8 7.5 11 4.3-1.2 7.5-5.9 7.5-11V5.4L12 2Z" />
                    <path d="m8.7 12.1 2.1 2.1 4.6-4.7" />
                  </svg>
                  <svg v-else viewBox="0 0 24 24" aria-hidden="true">
                    <circle cx="12" cy="8" r="3.4" />
                    <path d="M5.2 21c.7-3.8 3.2-5.8 6.8-5.8s6.1 2 6.8 5.8" />
                  </svg>
                </span>
                <span>
                  <strong>{{ username }}</strong>
                  <small>{{ isAdmin ? "管理员" : "普通用户" }}</small>
                </span>
              </div>
              <div class="mobile-account-actions">
                <button
                  v-if="canSwitchRole"
                  type="button"
                  @click="switchRoleFromMobile"
                >切换身份</button>
                <button class="mobile-logout-button" type="button" @click="logoutFromMobile">
                  退出登录
                </button>
              </div>
            </footer>
          </aside>
        </div>
      </Transition>

      <template v-if="isQueryWorkspace">
        <section ref="chatContainer" class="chat-scroll">
          <div class="chat-container">
            <div v-if="messages.length === 0" class="welcome-panel">
              <div class="welcome-orb">
                <img :src="currentDatasetConfig.iconAsset" :alt="`${currentDatasetConfig.label} 图标`" />
              </div>
              <h2>{{ currentDatasetConfig.heroTitle }}</h2>
              <p class="welcome-desc">
                {{ currentDatasetConfig.heroDescription }}
              </p>
              <img
                v-if="currentDataset === 'GMQA'"
                class="welcome-ontology-image"
                src="/sys_ontology.png?v=20260726"
                alt="知微见著多源异构数据联邦查询与管理多智能体流程图"
              />
              <div class="example-grid">
                <button
                  v-for="(example, index) in currentDatasetConfig.examples"
                  :key="`${currentDataset}-${index}`"
                  class="example-card"
                  type="button"
                  :title="example.text"
                  @click="useExample(example.text)"
                >
                  <span class="example-no">{{
                    String(index + 1).padStart(2, "0")
                  }}</span>
                  <span class="example-tag">{{ example.tag }}</span>
                  <strong>{{ example.title }}</strong>
                  <small>{{ example.text }}</small>
                </button>
              </div>
            </div>

            <div
              v-for="(message, index) in messages"
              :key="
                message.uiKey ||
                message.message_id ||
                `${currentQueryId || 'message'}-${index}`
              "
              class="message-row"
              :class="message.type === 'user' ? 'from-user' : 'from-agent'"
            >
              <div class="avatar">
                <template v-if="message.type === 'user'">我</template>
                <img v-else :src="currentDatasetConfig.iconAsset" :alt="`${currentDatasetConfig.label} 图标`" />
              </div>

              <div
                v-if="message.type === 'user'"
                class="message-bubble user-message"
              >
                {{ message.content }}
              </div>

              <div v-else class="agent-stack">
                <AgentExecutionTrace
                  v-if="
                    (message.thinking && message.thinking.length > 0) ||
                    message.traceResult
                  "
                  :steps="message.thinking"
                  :result="message.traceResult"
                  :question="messages[index - 1]?.content || ''"
                  :error="
                    message.controlledStop
                      ? ''
                      : message.error ||
                        (message.queryFailures?.length ? '查询适配未完成' : '')
                  "
                  :running="message.loading"
                  :collapsed="message.thinkingCollapsed === true"
                  @update:collapsed="handleTraceCollapsed(message, $event)"
                  @activity="handleTraceActivity(message)"
                  @manual-interaction="lockTraceView(message)"
                />

                <section
                  v-if="
                    !message.loading &&
                    (message.mergedTable || message.explanation || message.runOptions)
                  "
                  class="message-bubble agent-message"
                >
                  <div
                    v-if="message.runOptions"
                    class="result-audit-banner"
                    :class="{
                      warning:
                        !message.runOptions.use_ontology ||
                        !message.runOptions.use_repair ||
                        message.degradedSubqueries?.length ||
                        message.queryFailures?.length ||
                        message.aggregationWarnings?.length,
                    }"
                  >
                    <div class="result-audit-modes">
                      <strong>本次运行条件</strong>
                      <span :class="{ off: !message.runOptions.use_ontology }">
                        本体 {{ message.runOptions.use_ontology ? 'ON' : 'OFF' }}
                      </span>
                      <span :class="{ off: !message.runOptions.use_repair }">
                        修复 {{ message.runOptions.use_repair ? 'ON' : 'OFF' }}
                      </span>
                    </div>
                    <p v-if="!message.runOptions.use_ontology">
                      未加载领域本体；该结果属于无语义约束基线，返回记录不代表回答正确。
                    </p>
                    <p v-if="!message.runOptions.use_repair">
                      未执行一阶逻辑 Rule 1–6 检查与改写；非法本体词会在访问数据库前被阻止，此消融模式不保证返回结果。
                    </p>
                    <p v-if="message.runOptions.strict_switch_isolation === false">
                      当前服务未启用严格开关隔离，数据集专用提示可能影响对照结果；本次运行不能作为消融证据。
                    </p>
                    <p v-if="message.degradedSubqueries?.length">
                      子查询 {{ message.degradedSubqueries.join('、') }} 已降级，当前结果不可作为完整答案。
                    </p>
                    <div
                      v-for="failure in message.queryFailures"
                      :key="`${failure.subquery_id}-${failure.code}`"
                      class="query-failure-notice"
                    >
                      <strong>{{ queryFailureTitle(failure) }}</strong>
                      <span>{{ queryFailureDescription(failure) }}</span>
                      <code>{{ failure.code }}</code>
                    </div>
                    <p v-for="warning in message.aggregationWarnings" :key="warning">
                      {{ warning }}。当前结果只是分层名单，不能作为完整关联答案。
                    </p>
                  </div>
                  <div
                    v-if="message.mergedTable && !message.aggregationWarnings?.length"
                    class="merged-table-section"
                  >
                    <div class="merged-table-header">
                      <h3>联合汇总表</h3>
                      <button
                        v-if="message.mergedCsv"
                        class="download-btn"
                        type="button"
                        @click="downloadMergedCsv(message)"
                      >
                        下载 CSV
                      </button>
                    </div>
                    <div
                      class="result-block merged-table-scroll"
                      v-html="
                        renderMarkdown(
                          stripMergedTableTitle(message.mergedTable),
                        )
                      "
                    ></div>
                  </div>
                  <div
                    v-if="message.explanation"
                    class="result-block explanation"
                    v-html="renderMarkdown(message.explanation)"
                  ></div>
                </section>

                <section
                  v-if="
                    message.loading &&
                    (!message.thinking || message.thinking.length === 0)
                  "
                  class="loading-card"
                >
                  <span class="loader"></span>
                  <span>正在规划查询并访问数据源...</span>
                </section>

                <section
                  v-if="message.controlledStop"
                  class="message-bubble safe-stop-message"
                >
                  <strong>已安全停止</strong>
                  <span>{{ message.stopMessage }}</span>
                </section>

                <section
                  v-if="message.error"
                  class="message-bubble error-message"
                >
                  {{ message.error }}
                </section>
              </div>
            </div>
          </div>
        </section>

        <footer class="prompt-dock">
          <div class="prompt-shell">
            <textarea
              ref="textareaRef"
              v-model="inputText"
              class="prompt-input"
              rows="1"
              :placeholder="promptPlaceholder"
              :disabled="isProcessing || !queryRuntimeGuard.allowed"
              @input="adjustTextareaHeight"
              @keydown="handleKeydown"
            ></textarea>
            <button
              class="send-button"
              type="button"
              :disabled="!inputText.trim() || isProcessing || !queryRuntimeGuard.allowed"
              @click="sendQuery"
            >
              {{ isProcessing ? "查询中" : "发送" }}
            </button>
          </div>
          <!-- 用户只能查看管理员设定的当前模型；功能开关保留为本次查询选项。 -->
          <div class="prompt-controls">
            <div class="control-left">
              <!-- 本体 Toggle -->
              <button
                class="toggle-btn"
                :class="{ active: useOntology }"
                type="button"
                :disabled="isProcessing"
                @click="useOntology = !useOntology"
                title="开启本体约束生成 SPARQL"
              >
                <span class="toggle-icon">{{ useOntology ? '🧬' : '🧬' }}</span>
                <span class="toggle-label">本体</span>
                <span class="toggle-track">
                  <span class="toggle-thumb"></span>
                </span>
              </button>
              <!-- 修复 Toggle -->
              <button
                class="toggle-btn"
                :class="{ active: useRepair }"
                type="button"
                :disabled="isProcessing"
                @click="useRepair = !useRepair"
                title="开启语义修复（一阶逻辑规则）"
              >
                <span class="toggle-icon">{{ useRepair ? '🔧' : '🔧' }}</span>
                <span class="toggle-label">修复</span>
                <span class="toggle-track">
                  <span class="toggle-thumb"></span>
                </span>
              </button>
            </div>
            <div class="control-right">
              <span class="current-model-badge">
                当前模型：{{ currentModelName || "加载中" }}
              </span>
            </div>
          </div>
        </footer>
      </template>
      <section v-else class="page-router-view">
        <RouterView />
      </section>
    </main>

  </div>
</template>

<script>
import axios from "axios";
import DOMPurify from "dompurify";
import { marked } from "marked";
import { v4 as uuidv4 } from "uuid";
import { nextTick } from "vue";
import appConfig from "./config.js";
import AgentExecutionTrace from "./components/query/AgentExecutionTrace.vue";
import {
  resolveThinkingTrace,
  withThinkingTrace,
} from "./utils/queryHistoryTrace.js";
import { getQueryRuntimeGuard } from "./utils/queryRuntimeGuard.js";

export default {
  name: "App",
  components: { AgentExecutionTrace },
  data() {
    // data() 返回主查询页的响应式状态；其中数据变化后，Vue 会自动重绘页面。
    return {
      // 会话与消息：sessionId 用于请求历史，messageIdMap 用于接收 Socket.IO 实时思考过程。
      sessionId: null,
      currentQueryId: null,
      queryHistory: [],
      messages: [],
      // 页面交互：输入框、加载状态、当前应用领域和主题。
      inputText: "",
      isProcessing: false,
      messageIdMap: {},
      currentThinkingMessage: null,
      currentDataset: appConfig.DEFAULT_DATASET,
      // 管理端领域文件树默认展开当前 GMQA，其他领域按需展开。
      adminTreeExpanded: { GMQA: true, RODI: false },
      themeMode: localStorage.getItem("fqma-theme") || "light",
      username: localStorage.getItem("fqma-username") || "用户",
      role: localStorage.getItem("fqma-role") || "user",
      accountRoles: (localStorage.getItem("fqma-roles") || localStorage.getItem("fqma-role") || "user")
        .split(",")
        .filter(Boolean),
      appConfig,
      // 当前模型由管理员在“智能体管理”统一配置，普通用户仅可查看。
      currentModelName: '',
      // 健康检查返回的进程实例 ID，用于确认页面连接的是哪一个 Python 进程。
      backendInstanceId: '',
      useOntology: true,
      useRepair: true,
      sidebarCollapsed: localStorage.getItem("fqma-sidebar-collapsed") === "true",
      // 窄屏不删除侧栏功能，而是通过这个抽屉状态完整呈现用户导航。
      mobileMenuOpen: false,
      viewportWidth: typeof window === "undefined" ? 1024 : window.innerWidth,
    };
  },
  watch: {
    // 登录页与角色切换页会更新 localStorage；路由变化时同步一次，确保普通用户
    // 进入查询台后能立即读取管理员配置的当前模型。
    $route(to) {
      this.mobileMenuOpen = false;
      this.syncAuthState();
      if (to.meta?.queryWorkspace && !this.isAdmin) {
        this.initializeUserWorkspace();
      }
    },
  },
  computed: {
    // computed 是"由现有状态推导出的值"；依赖变化时会自动重新计算。
    isAdmin() {
      return this.role === "admin";
    },
    canSwitchRole() {
      // 数据库中的管理员账号天然兼具普通用户身份；普通用户只有账号本身
      // 也拥有 admin 身份时，才可以返回管理员工作台。
      return this.isAdmin || this.accountRoles.includes("admin");
    },
    isQueryWorkspace() {
      return !this.isAdmin && Boolean(this.$route.meta.queryWorkspace);
    },
    queryRuntimeGuard() {
      return getQueryRuntimeGuard(
        window.location,
        {
          deploymentMode: this.appConfig.DEPLOYMENT_MODE,
          localWorkspaceUrl: this.appConfig.LOCAL_QUERY_WORKSPACE_URL,
          apiBaseUrl: this.appConfig.API_BASE_URL,
          socketBaseUrl:
            this.appConfig.SOCKET_BASE_URL || window.location.origin,
        },
      );
    },
    datasetOptions() {
      return Object.entries(this.appConfig.DATASETS)
        .filter(([, config]) => config.visibleInUser !== false)
        .map(([key, config]) => ({ key, config }));
    },
    adminDomainFolders() {
      return Object.entries(this.appConfig.DATASETS)
        .filter(([, config]) => config.visibleInAdmin !== false)
        .map(([key, config]) => ({
          key,
          backendDataset: config.backendDataset || key,
          label: config.adminLabel || config.label || `${key} 领域`,
          description: config.domain || config.label,
          questionSets: (config.questionSets || []).map((questionSet) => ({
            ...questionSet,
            count:
              questionSet.count ||
              this.appConfig.DATASETS[questionSet.key]?.questionCount ||
              0,
          })),
        }));
    },
    currentDatasetConfig() {
      return (
        this.appConfig.DATASETS[this.currentDataset] ||
        this.appConfig.DATASETS[appConfig.DEFAULT_DATASET]
      );
    },
    shouldShowBackButton() {
      return [
        "about",
        "admin-import",
        "admin-data",
        "admin-ontology",
        "admin-mappings",
        "admin-rules",
        "admin-agents",
        "admin-qa-pairs",
        "admin-logs",
      ].includes(this.$route.name);
    },
    datasetAccentStyle() {
      return {
        "--dataset-accent": this.currentDatasetConfig.accent,
        "--dataset-accent-soft": this.currentDatasetConfig.accentSoft,
      };
    },
    isMobileViewport() {
      return this.viewportWidth <= 860;
    },
    promptPlaceholder() {
      const base = `向 ${this.currentDatasetConfig.label} 提问`;
      return this.isMobileViewport
        ? base
        : `${base}，Enter 发送，Shift + Enter 换行`;
    },
  },
  mounted() {
    this.syncAuthState();
    this.handleViewportResize = () => {
      this.viewportWidth = window.innerWidth;
    };
    window.addEventListener("resize", this.handleViewportResize, { passive: true });
    // 只有普通用户工作台初始化查询会话并读取管理员设定的当前模型。
    if (!this.isAdmin && this.isQueryWorkspace) {
      this.initializeUserWorkspace();
    }
  },
  beforeUnmount() {
    if (this.handleViewportResize) {
      window.removeEventListener("resize", this.handleViewportResize);
    }
  },
  methods: {
    syncAuthState() {
      this.role = localStorage.getItem("fqma-role") || "user";
      this.accountRoles = (localStorage.getItem("fqma-roles") || this.role)
        .split(",")
        .filter(Boolean);
      this.username = localStorage.getItem("fqma-username") || "用户";
    },
    initializeUserWorkspace() {
      this.initSession();
      // local 模式要求本机闭环；server 模式要求正式页面与查询接口同源。
      if (!this.queryRuntimeGuard.allowed) return;
      this.setupSocketConnection();
      this.syncDatasetWithBackend();
      this.fetchRuntimeStatus();
      this.prepareQuickStartQuestion();
    },
    prepareQuickStartQuestion() {
      // 从“关于本项目”的快速开始入口进入时，预填推荐问题但不自动发送。
      const question = localStorage.getItem("fqma-quick-start-question");
      if (!question) return;
      localStorage.removeItem("fqma-quick-start-question");
      this.startNewQuery();
      this.inputText = question;
      nextTick(() => {
        this.adjustTextareaHeight();
        this.$refs.textareaRef?.focus();
      });
    },
    async syncDatasetWithBackend({
      dataset = this.currentDataset,
      notify = false,
    } = {}) {
      // 将浏览器当前选择的应用领域告诉 Flask；后端后续查询会使用这个应用领域。
      const datasetConfig =
        this.appConfig.DATASETS[dataset] ||
        this.appConfig.DATASETS[appConfig.DEFAULT_DATASET];
      try {
        await axios.post(
          `${appConfig.API_BASE_URL}/switch-dataset`,
          {
            dataset:
              datasetConfig?.backendDataset || dataset || appConfig.DEFAULT_DATASET,
          },
          { timeout: Math.min(appConfig.QUERY_TIMEOUT, 15000) },
        );
        return true;
      } catch (error) {
        console.error("同步应用领域失败:", error);
        if (notify) {
          alert("应用领域同步失败，已保留当前领域。请检查 VPN/网络或后端服务后重试。");
        }
        return false;
      }
    },
    async changeDataset(dataset) {
      // 先让后端确认切换成功，再更新 UI；失败时不得出现前后端领域不一致。
      if (this.isAdmin) return;
      if (!this.appConfig.DATASETS[dataset] || dataset === this.currentDataset)
        return;

      const previousDataset = this.currentDataset;

      if (!this.queryRuntimeGuard.allowed) {
        this.currentDataset = dataset;
        localStorage.setItem("geneti-dataset", dataset);
        this.startNewQuery();
        return;
      }

      const switched = await this.syncDatasetWithBackend({
        dataset,
        notify: true,
      });
      if (!switched) {
        this.currentDataset = previousDataset;
        localStorage.setItem("geneti-dataset", previousDataset);
        return;
      }

      this.currentDataset = dataset;
      localStorage.setItem("geneti-dataset", dataset);
      // 应用领域不同，旧问答不应和新应用领域混在同一对话中。
      this.startNewQuery();
    },
    initSession() {
      // sessionId 与历史缓存保存在 localStorage，刷新浏览器后仍能恢复。
      this.sessionId = localStorage.getItem("geneti-session-id");
      const savedDataset = localStorage.getItem("geneti-dataset");
      const savedConfig = this.appConfig.DATASETS[savedDataset];
      this.currentDataset =
        savedConfig && savedConfig.visibleInUser !== false
          ? savedDataset
          : appConfig.DEFAULT_DATASET;
      localStorage.setItem("geneti-dataset", this.currentDataset);

      if (this.sessionId) {
        this.loadHistory();
      } else {
        this.sessionId = uuidv4();
        localStorage.setItem("geneti-session-id", this.sessionId);
        this.queryHistory = [];
      }
    },
    setupSocketConnection() {
      // 监听后端 Socket.IO 的 thinking 事件，实现 Agent 思考过程的实时显示。
      if (!this.$socket) return;

      this.$socket.off("thinking");
      this.$socket.on("thinking", (msg) => {
        if (!msg || !msg.message_id) return;
        // message_id 把后端消息准确对应到当前页面中的哪一条系统回答。
        const sysMsg = this.messageIdMap[msg.message_id];
        if (!sysMsg) return;

        if (msg.type === "thinking" || msg.type === "print") {
          if (!sysMsg.thinking) sysMsg.thinking = [];
          // 先同步归档，再安排 DOM 更新。这样即使 HTTP 响应紧随最终 Socket
          // 事件返回，写入历史的也仍是完整轨迹，而不是只有最终结果。
          if (!sysMsg.traceViewLocked) sysMsg.thinkingCollapsed = false;
          sysMsg.thinking.push({
            type: msg.type,
            content: msg.data,
          });
          return;
        }

        if (msg.type === "result") {
          this.applyResultToMessage(sysMsg, msg.data);
          // Socket 与 HTTP 的到达次序不固定：若 HTTP 已创建历史项，这里补写；
          // 若尚未创建，sendQuery 会从同一个 sysMsg 生成完整快照。
          this.syncMessageTraceToHistory(sysMsg, msg.data);
        }
      });
    },
    loadHistory() {
      // 当前版本先从浏览器本地缓存恢复历史，不直接请求后端历史接口。
      const cachedHistory = localStorage.getItem("geneti-history-cache");
      if (!cachedHistory) {
        this.queryHistory = [];
        return;
      }

      try {
        const history = JSON.parse(cachedHistory);
        const deletedItems = JSON.parse(
          localStorage.getItem("geneti-deleted-queries") || "[]",
        );
        this.queryHistory = history.filter(
          (item) => !deletedItems.includes(item.id),
        );
      } catch (parseError) {
        console.error("解析历史记录失败:", parseError);
        this.queryHistory = [];
      }
    },
    persistHistoryCache() {
      // 历史归档属于附加能力，浏览器配额不足不能反过来把一次已经成功的
      // 联邦查询标成失败。保留当前页面结果，并明确记录缓存写入异常。
      try {
        localStorage.setItem(
          "geneti-history-cache",
          JSON.stringify(this.queryHistory),
        );
        return true;
      } catch (error) {
        console.error("保存查询历史失败（可能已达到浏览器存储上限）:", error);
        return false;
      }
    },
    async sendQuery() {
      // 1. 空问题或正在查询时，直接阻止重复提交。
      if (!this.inputText.trim() || this.isProcessing) return;
      if (!this.queryRuntimeGuard.allowed) return;

      const question = this.inputText.trim();
      this.isProcessing = true;

      // 查询前重新确认后端领域，防止初始同步失败后把 GMQA 问题送到 RODI（或反之）。
      const datasetReady = await this.syncDatasetWithBackend({
        dataset: this.currentDataset,
        notify: true,
      });
      if (!datasetReady) {
        this.isProcessing = false;
        return;
      }

      this.inputText = "";
      // Vue 需要先把长问题从 textarea 的 DOM 值中清掉，再重新量高度；
      // 否则手机端会保留上一题的 scrollHeight，出现一个很高的空输入框。
      await nextTick();
      this.adjustTextareaHeight();

      // 2. 先把用户问题与"加载中的系统消息"插入页面，让界面立即有反馈。
      this.messages.push({
        type: "user",
        content: question,
        uiKey: uuidv4(),
      });

      const message_id = uuidv4();
      const query_id = uuidv4();
      const systemMessage = {
        type: "system",
        loading: true,
        thinking: [],
        subqueries: null,
        tables: null,
        mergedTable: null,
        mergedCsv: null,
        explanation: null,
        error: null,
        controlledStop: false,
        stopMessage: null,
        traceResult: null,
        runOptions: null,
        degradedSubqueries: [],
        aggregationWarnings: [],
        queryFailures: [],
        answerComplete: null,
        validJointAnswerCount: 0,
        uiKey: message_id,
        message_id,
        // 查询过程默认展开；用户仍可手动收起。
        thinkingCollapsed: false,
        // 手动展开、收起或查看详情后，禁止流式事件改写视图和滚动位置。
        traceViewLocked: false,
        backendInstanceId: this.backendInstanceId,
      };

      this.messages.push(systemMessage);
      this.messageIdMap[message_id] = systemMessage;

      try {
        // 3. POST /api/query：模型由管理员统一设定，用户仅提交问题与本次查询开关。
        const response = await axios.post(
          `${appConfig.API_BASE_URL}/query`,
          {
            question,
            session_id: this.sessionId,
            message_id,
            // Socket.IO 默认会把服务器事件广播给所有连接。
            // 显式携带当前 sid，让后端只向本页面推送实时轨迹。
            socket_id: this.$socket?.connected ? this.$socket.id : null,
            dataset:
              this.currentDatasetConfig.backendDataset || this.currentDataset,
            use_ontology: this.useOntology,
            use_repair: this.useRepair,
          },
          { timeout: appConfig.QUERY_TIMEOUT },
        );

        const data = response.data;
        if (data.backend_instance_id) {
          this.backendInstanceId = data.backend_instance_id;
          systemMessage.backendInstanceId = data.backend_instance_id;
        }
        this.sessionId = data.session_id;
        localStorage.setItem("geneti-session-id", this.sessionId);

        // Socket.IO 通常会先推送结果；若没有收到，HTTP 返回也可作为兜底。
        if (data.result && systemMessage.loading) {
          this.applyResultToMessage(systemMessage, data.result);
        }

        // 4. 把本次问答写入本地历史列表，供左侧会话记录展示。
        this.archiveQuerySnapshot({
          queryId: query_id,
          messageId: message_id,
          question,
          message: systemMessage,
          result: data.result,
        });
      } catch (error) {
        systemMessage.loading = false;
        // Socket.IO 可能已先返回完整结果；此时 HTTP 超时不应覆盖已成功的页面结果。
        if (!systemMessage.traceResult) {
          systemMessage.error = this.queryRequestErrorMessage(error);
        }
        this.archiveQuerySnapshot({
          queryId: query_id,
          messageId: message_id,
          question,
          message: systemMessage,
        });
      } finally {
        // 无论成功、500、断网或超时，都必须恢复发送按钮和本体/修复开关。
        this.isProcessing = false;
      }
    },
    queryRequestErrorMessage(error) {
      if (error?.response?.data?.code === "QUERY_RATE_LIMITED") {
        return `${error.response.data.error}。未调用模型，发送按钮和开关已恢复。`;
      }
      if (
        error?.response?.status === 429 ||
        error?.response?.data?.code === "QUERY_BUSY"
      ) {
        return "上一条查询仍在执行，请稍后重试。发送按钮和开关已恢复。";
      }
      const timedOut =
        error?.code === "ECONNABORTED" ||
        /timeout/i.test(String(error?.message || ""));
      if (timedOut) {
        const seconds = Math.round(appConfig.QUERY_TIMEOUT / 1000);
        return `查询等待超过 ${seconds} 秒，已结束本次等待；发送按钮和开关已恢复。请确认 VPN/网络和后端状态后重试。`;
      }
      if (!error?.response) {
        return "网络连接中断，未收到完整查询结果；发送按钮和开关已恢复。请检查 VPN/网络后重试。";
      }
      const detail =
        error.response?.data?.error ||
        error.response?.data?.message ||
        `服务器返回 ${error.response.status}`;
      return `查询未完成：${detail}。发送按钮和开关已恢复。`;
    },
    archiveQuerySnapshot({ queryId, messageId, question, message, result }) {
      let response = message?.traceResult || result;
      if (typeof response === "string") {
        response = { success: true, explanation: response };
      }
      if (!response || typeof response !== "object") {
        response = {
          success: false,
          error: message?.error || "查询未完成",
          controlled_stop: message?.controlledStop === true,
          run_options: message?.runOptions || null,
        };
      }

      const snapshot = withThinkingTrace(response, message?.thinking || []);
      const existing = this.queryHistory.find(
        (item) => item.message_id === messageId,
      );
      if (existing) {
        existing.response = snapshot;
        existing.backend_instance_id = this.backendInstanceId;
      } else {
        this.queryHistory.unshift({
          id: queryId,
          message_id: messageId,
          dataset: this.currentDataset,
          user_message: question,
          timestamp: new Date().toISOString(),
          response: snapshot,
          backend_instance_id: this.backendInstanceId,
        });
      }
      this.currentQueryId = queryId;
      this.persistHistoryCache();
    },
    applyResultToMessage(message, result) {
      // 将后端不同格式的结果统一映射为前端系统消息需要的字段。
      message.loading = false;
      message.traceResult = result;

      if (typeof result === "string") {
        message.explanation = result;
        if (!message.traceViewLocked) message.thinkingCollapsed = false;
        return;
      }

      // 失败响应同样携带本次请求的本体/修复开关快照。必须先保存再判断
      // success，否则一次“修复 OFF”的消融失败会在界面上伪装成无缘由的
      // Mapping 异常，用户也无法确认这次查询到底采用了哪组运行条件。
      message.runOptions = result?.run_options || null;
      message.queryFailures = Array.isArray(result?.query_failures)
        ? result.query_failures
        : [];
      message.controlledStop = result?.controlled_stop === true;
      message.stopMessage = result?.user_message || null;

      if (result?.success === false) {
        if (message.controlledStop) {
          message.error = null;
          message.answerComplete = false;
          message.validJointAnswerCount = 0;
          message.subqueries = result?.subqueries || [];
          message.degradedSubqueries = result?.degraded_subqueries || [];
          message.aggregationWarnings = result?.aggregation_warnings || [];
          message.tables = null;
          message.mergedTable = null;
          message.mergedCsv = null;
          message.explanation = null;
        } else {
          message.error = result.error || "查询失败";
        }
        if (!message.traceViewLocked) message.thinkingCollapsed = false;
        return;
      }

      message.subqueries = result?.subqueries || null;
      message.degradedSubqueries = result?.degraded_subqueries || [];
      message.aggregationWarnings = result?.aggregation_warnings || [];
      message.answerComplete = result?.answer_complete ?? null;
      message.validJointAnswerCount = Number(result?.valid_joint_answer_count || 0);
      message.tables = result?.tables || null;
      message.mergedTable = result?.merged_table || null;
      message.mergedCsv = result?.merged_csv || null;
      message.explanation = result?.explanation || null;
      message.error = result?.error || null;
      if (!message.traceViewLocked) message.thinkingCollapsed = false;
    },
    syncMessageTraceToHistory(message, result = null) {
      if (!message?.message_id) return;
      const record = this.queryHistory.find(
        (item) => item.message_id === message.message_id,
      );
      if (!record) return;

      record.response = withThinkingTrace(
        result || message.traceResult || record.response,
        message.thinking,
      );
      this.persistHistoryCache();
    },
    startNewQuery() {
      // 清空当前聊天显示，但不删除浏览器中已经保存的历史记录。
      if (this.isAdmin) return;
      this.messages = [];
      this.currentQueryId = null;
      this.messageIdMap = {};
      this.currentThinkingMessage = null;
      // 在管理页点击「新建查询」时，先切回查询工作台再清空。
      if (this.$route.name !== "user-query") {
        this.$router.push("/user/query");
      }
      nextTick(() => {
        const container = this.$refs.chatContainer;
        if (container) container.scrollTop = 0;
      });
    },
    toggleMobileMenu() {
      this.mobileMenuOpen = !this.mobileMenuOpen;
    },
    closeMobileMenu() {
      this.mobileMenuOpen = false;
    },
    startMobileNewQuery() {
      this.closeMobileMenu();
      this.startNewQuery();
    },
    async changeDatasetFromMobile(dataset) {
      // 复用桌面端同一条后端同步链路，避免手机端只改显示而没有真的切换数据源。
      this.closeMobileMenu();
      await this.changeDataset(dataset);
    },
    async selectMobileHistory(query) {
      // 历史会话只回放缓存结果，不重新调用模型。
      this.closeMobileMenu();
      await this.selectQuery(query);
    },
    async switchRoleFromMobile() {
      this.closeMobileMenu();
      await this.switchRole();
    },
    logoutFromMobile() {
      this.closeMobileMenu();
      this.logout();
    },
    logout() {
      // token 是无状态的，登出只需清理本地凭证并回到登录页。
      if (!confirm("确定退出登录吗？")) return;
      localStorage.removeItem("fqma-token");
      localStorage.removeItem("fqma-role");
      localStorage.removeItem("fqma-roles");
      localStorage.removeItem("fqma-username");
      this.$router.replace("/login");
    },
    async switchRole() {
      // 不能只跳路由：切换身份时必须先换取目标身份的令牌。
      const targetRole = this.isAdmin ? "user" : "admin";
      try {
        const { data } = await axios.post(
          `${appConfig.API_BASE_URL}/switch-role`,
          { requested_role: targetRole },
          { timeout: 15000 },
        );
        localStorage.setItem("fqma-token", data.token);
        localStorage.setItem("fqma-role", data.role);
        localStorage.setItem("fqma-roles", (data.roles || [data.role]).join(","));
        this.role = data.role;
        this.accountRoles = data.roles || [data.role];
        await this.$router.replace(
          targetRole === "admin" ? "/admin/dashboard" : "/user/query",
        );
      } catch (error) {
        alert(error.response?.data?.error || "身份切换失败，请稍后重试。");
      }
    },
    async selectQuery(query) {
      // 从历史列表恢复一条问答到主聊天区域，不重新调用模型。
      const record = this.queryHistory.find((q) => q.id === query.id);
      if (!record) {
        alert("该会话不存在。");
        return;
      }

      let targetDataset = this.currentDataset;
      if (record.dataset && this.appConfig.DATASETS[record.dataset]) {
        const recordDataset = this.appConfig.DATASETS[record.dataset];
        targetDataset = recordDataset.parentDomain || record.dataset;
      }

      // 历史记录可以来自另一应用领域；先同步后端，再让左侧高亮和本地缓存跟随切换。
      if (this.queryRuntimeGuard.allowed) {
        const synced = await this.syncDatasetWithBackend({
          dataset: targetDataset,
          notify: true,
        });
        if (!synced) return;
      }

      this.currentQueryId = query.id;
      this.currentDataset = targetDataset;
      localStorage.setItem("geneti-dataset", targetDataset);
      this.messages = [
        {
          type: "user",
          content: record.user_message || record.question,
          uiKey: `${record.id}-user`,
        },
        {
          type: "system",
          loading: false,
          thinking: resolveThinkingTrace(record.response),
          subqueries: record.response?.subqueries || null,
          tables: record.response?.tables || null,
          mergedTable: record.response?.merged_table || null,
          mergedCsv: record.response?.merged_csv || null,
          explanation: record.response?.explanation || null,
          error: record.response?.controlled_stop
            ? null
            : record.response?.error || null,
          controlledStop: record.response?.controlled_stop === true,
          stopMessage: record.response?.user_message || null,
          traceResult: record.response || null,
          runOptions: record.response?.run_options || null,
          degradedSubqueries: record.response?.degraded_subqueries || [],
          aggregationWarnings: record.response?.aggregation_warnings || [],
          queryFailures: record.response?.query_failures || [],
          answerComplete: record.response?.answer_complete ?? null,
          validJointAnswerCount: Number(record.response?.valid_joint_answer_count || 0),
          uiKey: `${record.id}-system`,
          message_id: null,
          thinkingCollapsed: false,
          traceViewLocked: false,
        },
      ];
      nextTick(() => {
        const container = this.$refs.chatContainer;
        if (container) container.scrollTop = 0;
      });
    },
    handleTraceCollapsed(message, collapsed) {
      this.lockTraceView(message);
      message.thinkingCollapsed = collapsed;
    },
    handleTraceActivity(message) {
      // 流式节点只更新内容，不抢占评委正在讲解的视口。
      // 用户可以手动滚动；任何新 Agent 事件都不会把页面拉到底部。
      void message;
    },
    lockTraceView(message) {
      if (!message) return;
      message.traceViewLocked = true;
    },
    deleteQuery(queryId) {
      // 当前版本删除的是浏览器本地缓存中的会话记录。
      if (!confirm("确定删除这条会话记录吗？")) return;
      this.queryHistory = this.queryHistory.filter((q) => q.id !== queryId);
      if (this.currentQueryId === queryId) this.startNewQuery();

      const deletedItems = JSON.parse(
        localStorage.getItem("geneti-deleted-queries") || "[]",
      );
      deletedItems.push(queryId);
      localStorage.setItem(
        "geneti-deleted-queries",
        JSON.stringify(deletedItems),
      );
      this.persistHistoryCache();
    },
    clearAllHistory() {
      // 清空本地的所有历史缓存与被删除记录 ID。
      if (!confirm("确定清空所有历史记录吗？此操作不可恢复。")) return;
      this.queryHistory = [];
      this.messages = [];
      this.currentQueryId = null;
      localStorage.removeItem("geneti-history-cache");
      localStorage.setItem("geneti-deleted-queries", JSON.stringify([]));
    },
    useExample(text) {
      // 点击示例问题后自动填入输入框并立即发送。
      if (!this.queryRuntimeGuard.allowed) return;
      this.inputText = text;
      nextTick(() => {
        this.adjustTextareaHeight();
        this.sendQuery();
      });
    },
    toggleTheme() {
      // 切换明暗主题，并记住用户选择。
      this.themeMode = this.themeMode === "light" ? "dark" : "light";
      localStorage.setItem("fqma-theme", this.themeMode);
    },
    toggleSidebarCollapsed() {
      this.sidebarCollapsed = !this.sidebarCollapsed;
      localStorage.setItem(
        "fqma-sidebar-collapsed",
        String(this.sidebarCollapsed),
      );
    },
    isAdminFolderExpanded(key) {
      return this.adminTreeExpanded[key] !== false;
    },
    toggleAdminFolder(key) {
      // 收起态只保留一级图标。点击领域图标时先展开侧栏，再展示对应文件树，
      // 既避免窄栏滚动，也不丢失任何资产入口。
      if (this.sidebarCollapsed) {
        this.sidebarCollapsed = false;
        localStorage.setItem("fqma-sidebar-collapsed", "false");
        this.adminTreeExpanded = {
          ...this.adminTreeExpanded,
          [key]: true,
        };
        return;
      }
      this.adminTreeExpanded = {
        ...this.adminTreeExpanded,
        [key]: !this.isAdminFolderExpanded(key),
      };
    },
    returnToPreviousPage() {
      // 独立说明页和管理页返回：优先浏览器后退；没有历史时回当前角色首页。
      if (window.history.length > 1) {
        this.$router.back();
        return;
      }
      this.$router.push(this.isAdmin ? "/admin/dashboard" : "/user/query");
    },
    handleKeydown(event) {
      // Enter 发送问题，Shift + Enter 保留给用户输入换行。
      if (event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        this.sendQuery();
      }
    },
    adjustTextareaHeight() {
      // 根据输入内容高度自动扩展文本框，但限制最大高度避免占满页面。
      const textarea = this.$refs.textareaRef;
      if (!textarea) return;
      const maxHeight = this.isMobileViewport
        ? 104
        : window.innerHeight <= 820
          ? 132
          : 180;
      textarea.style.height = "auto";
      textarea.style.height = `${Math.min(textarea.scrollHeight, maxHeight)}px`;
    },
    truncateText(text, maxLength) {
      // 历史列表用：超长文本截断并添加省略号。
      if (!text) return "";
      return text.length <= maxLength
        ? text
        : `${text.substring(0, maxLength)}...`;
    },
    formatTime(timestamp) {
      // 将时间戳转成"刚刚 / 几分钟前 / 几小时前 / 日期"的友好展示。
      if (!timestamp) return "";
      const date = new Date(timestamp);
      const now = new Date();
      const diff = now - date;

      if (diff < 60000) return "刚刚";
      if (diff < 3600000) return `${Math.floor(diff / 60000)} 分钟前`;
      if (diff < 86400000) return `${Math.floor(diff / 3600000)} 小时前`;
      return date.toLocaleDateString();
    },
    renderMarkdown(text) {
      // 后端回答可包含 Markdown；在 v-html 渲染前必须移除脚本和危险属性。
      const html = String(marked.parse(text || ""));
      return DOMPurify.sanitize(html, { USE_PROFILES: { html: true } });
    },
    queryFailureTitle(failure) {
      return failure?.code === "UNMAPPED_VOCABULARY"
        ? `Q${failure.subquery_id} 词表校验未通过`
        : `Q${failure?.subquery_id || "?"} 映射覆盖不足`;
    },
    queryFailureDescription(failure) {
      if (failure?.code === "UNMAPPED_VOCABULARY") {
        const predicates = (failure.unmapped_predicates || []).join("、");
        return `生成查询包含本体或映射未声明的词项${predicates ? `（${predicates}）` : ""}；系统未访问数据库，未产生查询结果。`;
      }
      return "当前原子子查询没有单一数据源完整覆盖；系统未删除约束或盲目执行。";
    },
    stripMergedTableTitle(text) {
      // 合并表格下载/显示时，移除模型可能附带的 Markdown 标题。
      return (text || "").replace(/^#{1,6}\s*联合汇总表\s*\n+/i, "");
    },
    openDatasetJson() {
      // 跳转到 GMQA 应用领域浏览页面
      if (this.isAdmin) return;
      this.$router.push('/gmqa-browser');
    },
    downloadMergedCsv(message) {
      // 将后端返回的 CSV 文本转成浏览器 Blob，并模拟点击下载链接。
      if (!message?.mergedCsv) return;
      const csvContent = "\ufeff" + message.mergedCsv;
      const blob = new Blob([csvContent], { type: "text/csv;charset=utf-8;" });
      const url = window.URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `zhiwei_jianzhu_merged_result_${Date.now()}.csv`;
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      window.URL.revokeObjectURL(url);
    },
    async fetchRuntimeStatus() {
      if (!this.queryRuntimeGuard.allowed) return;

      const [modelsResult, healthResult] = await Promise.allSettled([
        axios.get(`${appConfig.API_BASE_URL}/models`),
        axios.get(`${appConfig.API_BASE_URL}/health`),
      ]);

      if (modelsResult.status === "fulfilled") {
        const data = modelsResult.value.data || {};
        this.currentModelName = data.current_model || "";
        if (data.is_ontology !== undefined) this.useOntology = data.is_ontology;
        if (data.is_use_repair !== undefined) this.useRepair = data.is_use_repair;
      } else {
        console.warn("获取当前模型状态失败", modelsResult.reason);
      }

      if (healthResult.status === "fulfilled") {
        this.backendInstanceId = healthResult.value.data?.instance_id || "";
      } else {
        console.warn("获取本地后端实例失败", healthResult.reason);
      }
    },
  },
};
</script>

<style>
:root {
  color-scheme: light;
}

* {
  box-sizing: border-box;
  margin: 0;
  padding: 0;
}

html,
body,
#app {
  width: 100vw;
  height: 100vh;
  overflow: hidden;
}

body {
  font-family:
    "HarmonyOS Sans SC", "Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC",
    sans-serif;
}

button,
textarea {
  font: inherit;
}

button {
  cursor: pointer;
}

#app {
  --bg: #f5f8ff;
  --sidebar: rgba(248, 251, 255, 0.88);
  --surface: rgba(255, 255, 255, 0.82);
  --surface-solid: #ffffff;
  --surface-soft: #f3f7ff;
  --text: #172033;
  --muted: #687386;
  --muted-2: #9aa5b8;
  --line: rgba(35, 50, 82, 0.1);
  --shadow: 0 22px 64px rgba(52, 78, 123, 0.13);
  --shadow-soft: 0 12px 36px rgba(52, 78, 123, 0.09);
  --danger: #b42318;
  --success: #18b879;
  display: grid;
  grid-template-columns: clamp(280px, 20vw, 336px) minmax(760px, 1fr);
  gap: 12px;
  padding: 12px;
  color: var(--text);
  background:
    radial-gradient(
      circle at 48% -10%,
      color-mix(in srgb, var(--dataset-accent) 22%, transparent),
      transparent 32%
    ),
    radial-gradient(
      circle at 95% 8%,
      rgba(33, 197, 215, 0.14),
      transparent 28%
    ),
    linear-gradient(180deg, #f8fbff 0%, var(--bg) 100%);
}

#app.sidebar-collapsed {
  grid-template-columns: 72px minmax(760px, 1fr);
}

#app.theme-dark {
  color-scheme: dark;
  --bg: #0d121c;
  --sidebar: rgba(16, 22, 34, 0.84);
  --surface: rgba(25, 33, 49, 0.78);
  --surface-solid: #172033;
  --surface-soft: #111a2a;
  --text: #eef4ff;
  --muted: #a2aec3;
  --muted-2: #6f7b91;
  --line: rgba(221, 231, 255, 0.1);
  --shadow: 0 26px 74px rgba(0, 0, 0, 0.34);
  --shadow-soft: 0 16px 44px rgba(0, 0, 0, 0.25);
  --danger: #ff8a7c;
  --success: #37d792;
  background:
    radial-gradient(
      circle at 46% -12%,
      color-mix(in srgb, var(--dataset-accent) 28%, transparent),
      transparent 34%
    ),
    radial-gradient(
      circle at 98% 8%,
      rgba(33, 197, 215, 0.16),
      transparent 30%
    ),
    linear-gradient(180deg, #101827 0%, var(--bg) 100%);
}

.sidebar-collapse-toggle {
  position: absolute;
  top: 15px;
  right: 14px;
  z-index: 3;
  display: grid;
  width: 32px;
  height: 32px;
  place-items: center;
  color: var(--dataset-accent);
  background: color-mix(in srgb, var(--surface-solid) 94%, transparent);
  border: 1px solid color-mix(in srgb, var(--dataset-accent) 25%, var(--line));
  border-radius: 10px;
  box-shadow: 0 7px 16px rgba(39, 62, 101, 0.12);
  backdrop-filter: blur(16px);
  transition:
    background 0.18s ease,
    color 0.18s ease,
    transform 0.18s ease;
}

.sidebar-collapse-toggle:hover {
  color: #fff;
  background: var(--dataset-accent);
  transform: translateY(-1px);
}

.sidebar-collapse-toggle span {
  font-size: 21px;
  font-weight: 900;
  line-height: 1;
}

.app-sidebar {
  position: relative;
  display: flex;
  flex-direction: column;
  min-height: 0;
  padding: 18px 14px;
  background: var(--sidebar);
  border: 1px solid color-mix(in srgb, var(--line) 82%, #fff);
  border-radius: 24px;
  backdrop-filter: blur(22px);
  box-shadow: 0 16px 42px rgba(50, 72, 108, 0.11);
  overflow: hidden;
}

#app.sidebar-collapsed .app-sidebar {
  padding: 14px 8px;
}

#app.sidebar-collapsed .brand {
  display: flex;
  align-items: center;
  justify-content: center;
  /* 顶部折叠按钮与品牌标识同宽、共用中心线，避免出现悬空的空白区域。 */
  padding: 66px 0 16px;
}

#app.sidebar-collapsed .brand-mark {
  display: grid;
  width: 48px;
  height: 48px;
  flex-basis: 48px;
  place-items: center;
  padding: 0;
  background: transparent;
  border: 0;
  box-shadow: none;
}

#app.sidebar-collapsed .brand-mark img {
  width: 44px;
  height: 44px;
}

#app.sidebar-collapsed .brand-copy,
#app.sidebar-collapsed .sidebar-actions,
#app.sidebar-collapsed .sidebar-card,
#app.sidebar-collapsed .history-area,
#app.sidebar-collapsed .section-head,
#app.sidebar-collapsed .tree-section-label,
#app.sidebar-collapsed .tree-folder-copy,
#app.sidebar-collapsed .tree-qa-heading,
#app.sidebar-collapsed .tree-qa-link small,
#app.sidebar-collapsed .dataset-copy,
#app.sidebar-collapsed .dataset-desc,
#app.sidebar-collapsed .history-title,
#app.sidebar-collapsed .history-copy,
#app.sidebar-collapsed .history-empty,
#app.sidebar-collapsed .history-dot,
#app.sidebar-collapsed .delete-query,
#app.sidebar-collapsed .user-copy,
#app.sidebar-collapsed .switch-button,
#app.sidebar-collapsed .logout-button {
  display: none;
}

/* 收起态是纯图标导航：主题设置留在展开态，避免留下失去语义的开关。 */
#app.sidebar-collapsed .theme-toggle {
  display: none;
}

#app.sidebar-collapsed .sidebar-collapse-toggle {
  right: auto;
  left: 50%;
  width: 48px;
  height: 48px;
  border-radius: 14px;
  transform: translateX(-50%);
}

#app.sidebar-collapsed .sidebar-collapse-toggle:hover {
  transform: translateX(-50%) translateY(-1px);
}

#app.sidebar-collapsed .new-chat {
  width: 48px;
  min-height: 48px;
  margin: 2px auto 14px;
  border: 1px solid color-mix(in srgb, var(--dataset-accent) 34%, transparent);
  border-radius: 14px;
}

#app.sidebar-collapsed .new-chat span:not(.new-chat-icon) {
  display: none;
}

#app.sidebar-collapsed .sidebar-card {
  padding: 7px;
  border-radius: 14px;
}

#app.sidebar-collapsed .dataset-option,
#app.sidebar-collapsed .history-item,
#app.sidebar-collapsed .admin-overview-link,
#app.sidebar-collapsed .tree-folder-button,
#app.sidebar-collapsed .tree-link {
  justify-content: center;
  min-height: 38px;
  padding: 0;
  font-size: 0;
}

#app.sidebar-collapsed .workspace-nav.admin-filetree {
  display: none;
}

#app.sidebar-collapsed .tree-folder,
#app.sidebar-collapsed .system-links,
#app.sidebar-collapsed .tree-children {
  width: auto;
  gap: 8px;
  justify-items: center;
}

/* 保险处理：收起态不渲染文件树，展开后再恢复全部领域资产入口。 */
#app.sidebar-collapsed .tree-children {
  display: none !important;
}

#app.sidebar-collapsed .admin-overview-link,
#app.sidebar-collapsed .tree-folder-button,
#app.sidebar-collapsed .tree-link,
#app.sidebar-collapsed .dataset-option,
#app.sidebar-collapsed .history-item {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  place-items: center;
  width: 48px;
  min-width: 48px;
  height: 48px;
  min-height: 48px;
  background: color-mix(in srgb, var(--surface-solid) 94%, transparent);
  border-color: color-mix(in srgb, var(--dataset-accent) 18%, var(--line));
  border-radius: 14px;
  box-shadow: 0 6px 16px rgba(39, 62, 101, 0.08);
  justify-content: normal;
}

#app.sidebar-collapsed .admin-overview-link,
#app.sidebar-collapsed .tree-folder-button,
#app.sidebar-collapsed .tree-link {
  margin-bottom: 0;
  margin-right: 0;
  margin-left: 0;
}

#app.sidebar-collapsed .dataset-option {
  display: flex;
}

#app.sidebar-collapsed .history-item {
  gap: 0;
}

#app.sidebar-collapsed .admin-overview-link > span,
#app.sidebar-collapsed .tree-link > span,
#app.sidebar-collapsed .tree-folder-icon {
  display: grid;
  width: 20px;
  place-items: center;
  font-size: 15px;
}

#app.sidebar-collapsed .tree-caret {
  display: none;
}

#app.sidebar-collapsed .tree-folder-button {
  gap: 0;
}

#app.sidebar-collapsed .tree-children {
  margin-left: 0;
  padding-left: 0;
  border-left: 0;
}

#app.sidebar-collapsed .tree-qa-link {
  margin-left: 0;
}

#app.sidebar-collapsed .user-bar {
  width: 48px;
  min-height: 48px;
  height: 48px;
  margin: auto auto 0;
  padding: 0;
  border-radius: 14px;
  justify-content: center;
}

#app.sidebar-collapsed .tree-qa-link b {
  display: none;
}

.brand {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 8px 46px 16px 10px;
}

.brand-mark {
  display: flex;
  width: 44px;
  height: 44px;
  flex: 0 0 44px;
}

.brand-mark img {
  width: 100%;
  height: 100%;
  filter: drop-shadow(0 12px 18px rgba(45, 86, 177, 0.28));
}

.brand-copy {
  display: grid;
  gap: 2px;
}

.brand-copy strong {
  font-size: 18px;
  letter-spacing: 0.01em;
}

.brand-copy span {
  color: var(--muted);
  font-size: 12px;
}

.sidebar-actions {
  display: grid;
  grid-template-columns: 1fr;
  gap: 8px;
  margin: 0 2px 14px;
}

.sidebar-actions button,
.sidebar-actions a {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 34px;
  color: var(--dataset-accent);
  font-size: 12px;
  font-weight: 800;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 8px;
  text-decoration: none;
}

.sidebar-actions button:hover,
.sidebar-actions a:hover,
.sidebar-actions a.active {
  background: var(--dataset-accent-soft);
}

.new-chat {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  min-height: 44px;
  margin: 2px 2px 14px;
  color: #fff;
  font-weight: 800;
  background: linear-gradient(135deg, var(--dataset-accent), #22c6d7);
  border: 0;
  border-radius: 16px;
  box-shadow: 0 16px 34px
    color-mix(in srgb, var(--dataset-accent) 25%, transparent);
  transition:
    transform 0.18s ease,
    box-shadow 0.18s ease;
}

.new-chat:hover {
  transform: translateY(-1px);
  box-shadow: 0 20px 42px
    color-mix(in srgb, var(--dataset-accent) 32%, transparent);
}

.new-chat-icon {
  display: grid;
  width: 22px;
  height: 22px;
  place-items: center;
  background: rgba(255, 255, 255, 0.2);
  border-radius: 8px;
}

.sidebar-card {
  padding: 12px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 20px;
  box-shadow: var(--shadow-soft);
}

.section-head,
.history-title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  color: var(--muted);
  font-size: 12px;
  font-weight: 800;
  letter-spacing: 0.04em;
}

.section-head small {
  color: var(--muted-2);
  font-weight: 600;
  letter-spacing: 0;
}

.dataset-list {
  display: grid;
  gap: 8px;
  margin-top: 11px;
}

.dataset-option {
  display: grid;
  grid-template-columns: 40px 1fr;
  gap: 10px;
  align-items: center;
  width: 100%;
  padding: 10px;
  color: var(--muted);
  text-align: left;
  background: transparent;
  border: 1px solid transparent;
  border-radius: 16px;
  transition:
    background 0.18s ease,
    border-color 0.18s ease,
    transform 0.18s ease;
}

.dataset-option:hover,
.dataset-option.active {
  color: var(--text);
  background: color-mix(
    in srgb,
    var(--dataset-accent-soft) 68%,
    var(--surface-solid)
  );
  border-color: color-mix(in srgb, var(--dataset-accent) 20%, var(--line));
}

.dataset-option:hover {
  transform: translateY(-1px);
}

.dataset-badge {
  display: flex;
  width: 40px;
  height: 40px;
  align-items: center;
  justify-content: center;
  padding: 9px;
  background: linear-gradient(135deg, var(--dataset-accent), #34c7d8);
  border-radius: 14px;
}

.dataset-badge img {
  width: 100%;
  height: 100%;
  object-fit: contain;
  filter: brightness(0) invert(1);
}

.dataset-copy {
  display: grid;
  gap: 2px;
  min-width: 0;
}

.dataset-copy strong {
  font-size: 14px;
}

.dataset-copy small,
.dataset-desc {
  color: var(--muted);
  font-size: 12px;
}

.dataset-desc {
  margin-top: 11px;
  line-height: 1.7;
}

.history-area {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
  margin-top: 16px;
}

.history-title {
  padding: 0 8px 8px;
}

.history-title button {
  color: var(--dataset-accent);
  background: transparent;
  border: 0;
  font-size: 12px;
  font-weight: 800;
}

.history-empty {
  display: grid;
  justify-items: center;
  gap: 8px;
  margin: 24px 10px;
  padding: 22px 10px;
  color: var(--muted-2);
  text-align: center;
  border: 1px dashed var(--line);
  border-radius: 18px;
}

.history-empty span {
  width: 32px;
  height: 4px;
  background: color-mix(in srgb, var(--dataset-accent) 28%, transparent);
  border-radius: 999px;
}

.history-empty p {
  color: var(--muted);
  font-size: 13px;
}

.history-empty small {
  font-size: 12px;
}

.history-list {
  display: grid;
  gap: 6px;
  min-height: 0;
  max-width: 100%;
  overflow-x: hidden;
  overflow-y: auto;
  padding: 0 2px 8px;
  -ms-overflow-style: none;
  scrollbar-width: none;
}

.history-item {
  display: grid;
  grid-template-columns: 8px 1fr 24px;
  gap: 10px;
  align-items: center;
  width: 100%;
  padding: 10px;
  color: var(--muted);
  text-align: left;
  background: transparent;
  border: 1px solid transparent;
  border-radius: 15px;
}

.history-item:hover,
.history-item.active {
  color: var(--text);
  background: var(--surface-solid);
  border-color: var(--line);
  box-shadow: var(--shadow-soft);
}

.history-dot {
  width: 6px;
  height: 6px;
  background: var(--dataset-accent);
  border-radius: 999px;
}

.history-copy {
  display: grid;
  gap: 4px;
  min-width: 0;
}

.history-copy strong {
  overflow: hidden;
  font-size: 13px;
  font-weight: 700;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.history-copy small {
  color: var(--muted-2);
  font-size: 11px;
}

.delete-query {
  display: grid;
  width: 24px;
  height: 24px;
  place-items: center;
  color: var(--muted-2);
  border-radius: 8px;
}

.delete-query:hover {
  color: var(--danger);
  background: color-mix(in srgb, var(--danger) 10%, transparent);
}

.theme-toggle {
  display: flex;
  align-items: center;
  justify-content: space-between;
  min-height: 42px;
  margin-top: 12px;
  padding: 8px 10px;
  color: var(--muted);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 15px;
}

.theme-toggle-track {
  position: relative;
  width: 44px;
  height: 24px;
  background: color-mix(
    in srgb,
    var(--dataset-accent) 20%,
    var(--surface-soft)
  );
  border-radius: 999px;
}

.theme-toggle-thumb {
  position: absolute;
  top: 3px;
  left: 3px;
  width: 18px;
  height: 18px;
  background: #fff;
  border-radius: 999px;
  box-shadow: 0 4px 10px rgba(0, 0, 0, 0.18);
  transition: transform 0.2s ease;
}

.theme-dark .theme-toggle-thumb {
  transform: translateX(20px);
}

/* 管理端采用文件管理器式领域树，而不是把资产入口平铺成按钮。 */
.workspace-nav.admin-filetree {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
  max-width: 100%;
  gap: 5px;
  margin: 0 2px 14px;
  overflow-x: hidden;
  overflow-y: auto;
  padding: 2px 4px 8px;
  -ms-overflow-style: none;
  scrollbar-width: none;
}

.workspace-nav.admin-filetree::-webkit-scrollbar,
.history-list::-webkit-scrollbar {
  display: none;
  width: 0;
  height: 0;
}

.admin-overview-link,
.tree-link {
  color: var(--muted);
  text-decoration: none;
}

.admin-overview-link {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 38px;
  margin-bottom: 8px;
  padding: 0 10px;
  color: var(--text);
  font-size: 13px;
  font-weight: 800;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 10px;
}

.admin-overview-link > span {
  color: var(--dataset-accent);
}

.tree-section-label {
  margin: 7px 8px 3px;
  color: var(--muted-2);
  font-size: 10px;
  font-weight: 800;
  letter-spacing: 0.1em;
}

.tree-section-label.system-label {
  margin-top: 13px;
}

.tree-folder {
  display: grid;
  gap: 3px;
}

.tree-folder-button {
  display: grid;
  grid-template-columns: 13px 18px minmax(0, 1fr);
  gap: 6px;
  align-items: center;
  width: 100%;
  min-height: 43px;
  padding: 7px 7px;
  color: var(--text);
  text-align: left;
  background: transparent;
  border: 1px solid transparent;
  border-radius: 10px;
}

.tree-folder-button:hover {
  background: color-mix(in srgb, var(--dataset-accent-soft) 55%, transparent);
}

.tree-caret {
  color: var(--muted-2);
  font-size: 18px;
  line-height: 1;
}

.tree-folder-icon {
  color: var(--dataset-accent);
  font-size: 15px;
}

.tree-folder-copy {
  display: grid;
  min-width: 0;
  gap: 2px;
}

.tree-folder-copy strong,
.tree-folder-copy small {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tree-folder-copy strong {
  font-size: 12px;
}

.tree-folder-copy small {
  color: var(--muted-2);
  font-size: 10px;
}

.tree-children {
  display: grid;
  gap: 2px;
  margin: 0 0 2px 21px;
  padding: 3px 0 3px 12px;
  border-left: 1px solid color-mix(in srgb, var(--dataset-accent) 24%, var(--line));
}

.tree-qa-heading {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 27px;
  padding: 0 8px;
  color: var(--muted);
  font-size: 12px;
  font-weight: 700;
}

.tree-qa-heading > span {
  width: 13px;
  color: var(--muted-2);
  text-align: center;
}

.tree-qa-link {
  margin-left: 12px;
}

.tree-qa-link b {
  flex: 1;
  font-size: 11px;
}

.tree-qa-link small {
  color: var(--muted-2);
  font-size: 9px;
  font-weight: 700;
}

.system-links {
  display: grid;
  gap: 3px;
  padding: 1px 0;
}

.tree-link {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 29px;
  padding: 0 8px;
  border: 1px solid transparent;
  border-radius: 7px;
  font-size: 12px;
  font-weight: 700;
}

.tree-link > span {
  width: 13px;
  color: var(--muted-2);
  text-align: center;
}

.admin-overview-link:hover,
.tree-link:hover {
  background: color-mix(in srgb, var(--dataset-accent-soft) 72%, var(--surface-solid));
}

.admin-overview-link.active,
.tree-link.active {
  color: var(--dataset-accent);
  background: color-mix(in srgb, var(--dataset-accent-soft) 86%, var(--surface-solid));
  border-color: color-mix(in srgb, var(--dataset-accent) 32%, var(--line));
}

.tree-link.active > span {
  color: var(--dataset-accent);
}

/* 侧边栏底部用户栏：头像、用户名/角色、退出按钮。 */
.user-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 42px;
  margin-top: 12px;
  padding: 8px 10px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 15px;
}

.user-badge {
  display: grid;
  flex-shrink: 0;
  width: 28px;
  height: 28px;
  place-items: center;
  color: #fff;
  font-size: 12px;
  font-weight: 800;
  background: linear-gradient(135deg, var(--dataset-accent), #22c6d7);
  border-radius: 9px;
}

.user-badge svg {
  width: 17px;
  height: 17px;
  fill: none;
  stroke: currentColor;
  stroke-linecap: round;
  stroke-linejoin: round;
  stroke-width: 1.8;
}

.user-copy {
  display: grid;
  flex: 1;
  min-width: 0;
  gap: 1px;
}

.user-copy strong {
  overflow: hidden;
  color: var(--text);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.user-copy small {
  color: var(--muted-2);
  font-size: 10px;
}

.switch-button {
  display: inline-flex;
  flex-shrink: 0;
  align-items: center;
  gap: 4px;
  min-height: 26px;
  padding: 0 9px;
  color: #fff;
  font-size: 11px;
  font-weight: 700;
  background: linear-gradient(135deg, var(--dataset-accent), #35bbdd);
  border: 1px solid transparent;
  border-radius: 7px;
  box-shadow: 0 3px 8px color-mix(in srgb, var(--dataset-accent) 24%, transparent);
  cursor: pointer;
  transition: transform 0.18s ease, box-shadow 0.18s ease;
}

.switch-button svg {
  width: 13px;
  height: 13px;
  fill: none;
  stroke: currentColor;
  stroke-linecap: round;
  stroke-linejoin: round;
  stroke-width: 2;
}

.switch-button:hover {
  box-shadow: 0 5px 12px color-mix(in srgb, var(--dataset-accent) 34%, transparent);
  transform: translateY(-1px);
}

.logout-button {
  flex-shrink: 0;
  min-height: 26px;
  padding: 0 10px;
  color: var(--danger);
  font-size: 11px;
  font-weight: 700;
  background: transparent;
  border: 1px solid color-mix(in srgb, var(--danger) 30%, var(--line));
  border-radius: 7px;
  cursor: pointer;
}

.logout-button:hover {
  background: color-mix(in srgb, var(--danger) 8%, transparent);
}

.app-main {
  position: relative;
  display: grid;
  grid-template-rows: auto minmax(0, 1fr) auto;
  min-width: 0;
  min-height: 0;
  /* 内容区铺满主界面；页面滚动条始终位于内容区域的最右侧。 */
  padding: 18px 14px 20px 30px;
}

/* 校徽作为背景识别元素，不预留侧栏宽度，内容和滚动条仍可铺满页面。 */
.page-emblem-corner {
  position: absolute;
  top: 14px;
  right: 42px;
  z-index: 0;
  display: block;
  width: 54px;
  height: 54px;
  object-fit: contain;
  pointer-events: none;
  filter: drop-shadow(0 7px 13px rgba(30, 77, 60, 0.14));
}

/* 页面内容统一位于主内容层，避免流式结果展开时发生遮挡。 */
.app-main > .page-back,
.app-main > .topbar,
.app-main > .chat-scroll,
.app-main > .prompt-dock,
.app-main > .page-router-view {
  position: relative;
  z-index: 1;
}

.topbar {
  display: grid;
  gap: 12px;
  width: min(100%, 1180px);
  margin: 0 auto 10px;
  padding: 4px 2px 12px;
}

/* 正常查询时仅保留零高度的网格占位，不展示运行环境诊断信息。 */
.topbar.empty {
  gap: 0;
  min-height: 0;
  margin: 0;
  padding: 0;
}

/* 桌面端使用侧栏；手机端由共享页头承载品牌、菜单和校徽。 */
.mobile-global-toolbar {
  display: none;
}

.mobile-nav-overlay {
  display: none;
}

.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}

.page-back {
  display: inline-flex;
  align-items: center;
  width: fit-content;
  gap: 7px;
  margin: 2px 0 8px 38px;
  padding: 7px 2px;
  color: var(--muted);
  font-size: 13px;
  font-weight: 800;
  background: transparent;
  border: 0;
  transition:
    color 0.18s ease,
    transform 0.18s ease;
}

.page-back span {
  font-size: 20px;
  line-height: 1;
}

.page-back:hover {
  color: var(--dataset-accent);
  transform: translateX(-2px);
}

.page-router-view {
  position: relative;
  min-height: 0;
  overflow: auto;
  scrollbar-gutter: stable;
}

.local-runtime-guard {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 20px;
  padding: 14px 16px;
  color: var(--danger);
  background: color-mix(in srgb, var(--danger) 8%, var(--surface-solid));
  border: 1px solid color-mix(in srgb, var(--danger) 28%, var(--line));
  border-radius: 16px;
}

.local-runtime-guard strong {
  display: block;
  margin-bottom: 4px;
  font-size: 14px;
}

.local-runtime-guard p {
  color: var(--muted);
  font-size: 12px;
  line-height: 1.55;
}

.local-runtime-guard a {
  flex: 0 0 auto;
  padding: 9px 13px;
  color: #fff;
  font-size: 13px;
  font-weight: 800;
  text-decoration: none;
  background: var(--danger);
  border-radius: 11px;
}

.chat-scroll {
  min-height: 0;
  overflow-y: auto;
  scrollbar-gutter: stable;
  /* 流式阶段更新不得通过浏览器滚动锚定拉动用户视口。 */
  overflow-anchor: none;
  padding: 4px 8px 18px;
}

.chat-container {
  width: min(100%, 1180px);
  min-height: 100%;
  margin: 0 auto;
}

.welcome-panel {
  display: flex;
  flex-direction: column;
  align-items: center;
  max-width: 980px;
  min-height: calc(100vh - 230px);
  margin: 0 auto;
  padding: clamp(14px, 2.5vh, 28px) 0 18px;
  text-align: center;
}

.welcome-orb {
  display: grid;
  width: 58px;
  height: 58px;
  place-items: center;
  margin-bottom: 8px;
  background:
    radial-gradient(
      circle at 34% 24%,
      rgba(255, 255, 255, 0.85),
      transparent 16%
    ),
    linear-gradient(135deg, var(--dataset-accent), #23c7d7);
  border-radius: 19px;
  box-shadow: 0 16px 36px
    color-mix(in srgb, var(--dataset-accent) 30%, transparent);
}

.welcome-orb img {
  width: 54%;
  height: 54%;
  object-fit: contain;
  filter: brightness(0) invert(1);
}

.welcome-panel h2 {
  width: min(100%, 760px);
  margin: 5px 0 7px;
  font-size: clamp(24px, 2.25vw, 32px);
  line-height: 1.24;
  letter-spacing: 0;
}

.welcome-desc {
  width: min(100%, 720px);
  color: var(--muted);
  font-size: 14px;
  line-height: 1.65;
}

.welcome-ontology-image {
  width: min(100%, 430px);
  height: auto;
  max-height: none;
  margin: 10px 0 8px;
  object-fit: contain;
  background: var(--surface-solid);
  border: 1px solid var(--line);
  border-radius: 12px;
  box-shadow: var(--shadow-soft);
}

.asset-actions,
.demo-path {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 9px;
  width: min(100%, 940px);
  margin-top: 12px;
}

.asset-actions a,
.demo-path a,
.demo-path button {
  display: inline-flex;
  align-items: center;
  min-height: 34px;
  padding: 0 12px;
  color: var(--dataset-accent);
  font-size: 12px;
  font-weight: 800;
  text-decoration: none;
  background: var(--surface-solid);
  border: 1px solid color-mix(in srgb, var(--dataset-accent) 22%, var(--line));
  border-radius: 8px;
}

.asset-actions a:hover,
.demo-path a:hover,
.demo-path button:hover {
  background: var(--dataset-accent-soft);
}

.showcase-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
  width: 100%;
  margin-top: 18px;
}

.showcase-card,
.innovation-table {
  text-align: left;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 8px;
  box-shadow: var(--shadow-soft);
}

.showcase-card {
  padding: 16px;
}

.showcase-card span {
  color: var(--dataset-accent);
  font-size: 12px;
  font-weight: 900;
}

.showcase-card h3 {
  margin: 8px 0 6px;
  font-size: 16px;
}

.showcase-card p {
  color: var(--muted);
  font-size: 13px;
  line-height: 1.7;
}

.innovation-table {
  display: grid;
  width: 100%;
  margin-top: 14px;
  overflow: hidden;
}

.innovation-row {
  display: grid;
  grid-template-columns: 0.85fr 1.4fr 1.25fr;
  min-height: 46px;
  border-bottom: 1px solid var(--line);
}

.innovation-row:last-child {
  border-bottom: 0;
}

.innovation-row > * {
  padding: 11px 12px;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.55;
  border-right: 1px solid var(--line);
}

.innovation-row > *:last-child {
  border-right: 0;
}

.innovation-row.head {
  background: var(--dataset-accent-soft);
}

.innovation-row.head b,
.innovation-row span:first-child {
  color: var(--text);
  font-weight: 900;
}

.demo-path {
  margin-top: 14px;
}

.capability-row {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
  margin: 22px 0 24px;
}

.capability-row span {
  padding: 7px 12px;
  color: var(--muted);
  font-size: 12px;
  font-weight: 700;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 999px;
}

.example-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
  width: 100%;
}

.example-card {
  display: grid;
  grid-template-rows: auto auto auto 1fr;
  gap: 6px;
  min-height: 154px;
  padding: 13px;
  color: var(--text);
  text-align: left;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 18px;
  box-shadow: var(--shadow-soft);
  backdrop-filter: blur(18px);
  transition:
    transform 0.2s ease,
    border-color 0.2s ease,
    box-shadow 0.2s ease;
}

.example-card:hover {
  border-color: color-mix(in srgb, var(--dataset-accent) 32%, var(--line));
  box-shadow: var(--shadow);
  transform: translateY(-3px);
}

.example-no {
  display: grid;
  width: 28px;
  height: 28px;
  place-items: center;
  color: var(--dataset-accent);
  font-size: 12px;
  font-weight: 900;
  background: var(--dataset-accent-soft);
  border-radius: 9px;
}

.example-tag {
  width: fit-content;
  padding: 3px 8px;
  color: var(--dataset-accent);
  font-size: 12px;
  font-weight: 800;
  background: var(--dataset-accent-soft);
  border-radius: 999px;
}

.example-card strong {
  font-size: 15px;
  line-height: 1.35;
}

.example-card small {
  display: -webkit-box;
  overflow: hidden;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.65;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 3;
}

.message-row {
  display: flex;
  gap: 12px;
  margin: 18px 0;
  animation: riseIn 0.22s ease both;
}

.message-row.from-user {
  flex-direction: row-reverse;
}

.avatar {
  display: grid;
  width: 40px;
  height: 40px;
  flex: 0 0 40px;
  place-items: center;
  color: #fff;
  font-size: 11px;
  font-weight: 900;
  background: linear-gradient(135deg, var(--dataset-accent), #22c7d7);
  border-radius: 15px;
  box-shadow: 0 14px 28px
    color-mix(in srgb, var(--dataset-accent) 20%, transparent);
}

.avatar img {
  width: 54%;
  height: 54%;
  object-fit: contain;
  filter: brightness(0) invert(1);
}

.from-user .avatar {
  background: linear-gradient(135deg, #4d87ff, #22c7d7);
}

.agent-stack {
  width: min(100%, 900px);
}

.message-bubble,
.loading-card {
  background: var(--surface-solid);
  border: 1px solid var(--line);
  box-shadow: var(--shadow-soft);
}

.message-bubble {
  max-width: 900px;
  padding: 16px 18px;
  border-radius: 20px;
  line-height: 1.75;
  word-break: break-word;
}

.user-message {
  max-width: 760px;
  color: #fff;
  background: linear-gradient(135deg, #4d87ff 0%, #23c7d7 100%);
  border: 0;
  border-top-right-radius: 7px;
  box-shadow: 0 18px 42px rgba(54, 125, 255, 0.2);
}

.agent-message {
  border-top-left-radius: 7px;
}

.result-audit-banner {
  padding: 13px 15px;
  margin-bottom: 17px;
  color: #17614f;
  background: #ecfbf5;
  border: 1px solid #a7e4cf;
  border-radius: 12px;
}

.result-audit-banner.warning {
  color: #8a3b12;
  background: #fff7e8;
  border-color: #f3bf70;
}

.result-audit-modes {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: 14px;
}

.result-audit-modes span {
  padding: 3px 9px;
  color: #17614f;
  font-size: 12px;
  font-weight: 800;
  background: #d8f6ea;
  border-radius: 999px;
}

.result-audit-modes span.off {
  color: #a23f18;
  background: #ffe2cc;
}

.result-audit-banner p {
  margin: 8px 0 0;
  font-size: 13px;
  font-weight: 650;
  line-height: 1.6;
}

.query-failure-notice {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 4px 10px;
  margin-top: 10px;
  padding: 10px 12px;
  background: rgb(255 255 255 / 58%);
  border: 1px solid rgb(210 92 53 / 28%);
  border-radius: 9px;
}

.query-failure-notice strong,
.query-failure-notice span {
  grid-column: 1;
}

.query-failure-notice strong { font-size: 13px; }
.query-failure-notice span { font-size: 12px; line-height: 1.55; }
.query-failure-notice code {
  grid-column: 2;
  grid-row: 1 / span 2;
  align-self: center;
  padding: 3px 7px;
  color: #8a3b12;
  font-size: 10px;
  background: #ffe7d5;
  border-radius: 6px;
}

.loading-card {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--muted);
  font-size: 13px;
}

.loading-card {
  width: fit-content;
  padding: 14px 16px;
  border-radius: 18px;
}

.loader {
  width: 19px;
  height: 19px;
  border: 3px solid color-mix(in srgb, var(--dataset-accent) 16%, transparent);
  border-top-color: var(--dataset-accent);
  border-radius: 999px;
  animation: spin 0.8s linear infinite;
}

.error-message {
  color: var(--danger);
  background: color-mix(in srgb, var(--danger) 10%, var(--surface-solid));
  border-color: color-mix(in srgb, var(--danger) 24%, var(--line));
}

.safe-stop-message {
  display: grid;
  gap: 4px;
  color: #80520a;
  background: color-mix(in srgb, #f2b84b 15%, var(--surface-solid));
  border-color: color-mix(in srgb, #d79a24 34%, var(--line));
}

.safe-stop-message strong { color: #99630b; }

.result-block {
  overflow-x: auto;
  max-width: 100%;
  font-size: 14px;
  -webkit-overflow-scrolling: touch;
}

.result-block + .result-block {
  margin-top: 16px;
}

.merged-table-section {
  margin-bottom: 18px;
}

.merged-table-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 8px;
}

.merged-table-header h3 {
  margin: 0;
  font-size: 15px;
}

.merged-table-scroll {
  max-width: 100%;
}

.download-btn {
  min-height: 30px;
  padding: 0 11px;
  color: var(--dataset-accent);
  font-size: 12px;
  font-weight: 800;
  background: var(--surface-solid);
  border: 1px solid var(--line);
  border-radius: 7px;
}

.download-btn:hover {
  background: var(--dataset-accent-soft);
}

.result-block table {
  width: max-content;
  min-width: 100%;
  margin: 12px 0;
  overflow: hidden;
  table-layout: auto;
  border-collapse: separate;
  border-spacing: 0;
  border: 1px solid var(--line);
  border-radius: 14px;
}

.result-block th,
.result-block td {
  padding: 10px 12px;
  text-align: left;
  vertical-align: top;
  white-space: nowrap;
  word-break: keep-all;
  border-bottom: 1px solid var(--line);
}

.result-block th {
  color: var(--text);
  background: var(--dataset-accent-soft);
}

.result-block th:nth-child(5n + 1),
.result-block td:nth-child(5n + 1) {
  background: color-mix(in srgb, #3d7dff 8%, var(--surface-solid));
}

.result-block th:nth-child(5n + 2),
.result-block td:nth-child(5n + 2) {
  background: color-mix(in srgb, #20b486 8%, var(--surface-solid));
}

.result-block th:nth-child(5n + 3),
.result-block td:nth-child(5n + 3) {
  background: color-mix(in srgb, #f4b740 10%, var(--surface-solid));
}

.result-block th:nth-child(5n + 4),
.result-block td:nth-child(5n + 4) {
  background: color-mix(in srgb, #e55f7a 7%, var(--surface-solid));
}

.result-block th:nth-child(5n) ,
.result-block td:nth-child(5n) {
  background: color-mix(in srgb, #7b61ff 7%, var(--surface-solid));
}

.result-block tr:last-child td {
  border-bottom: 0;
}

.result-block p,
.result-block ul,
.result-block ol {
  margin: 0 0 12px;
}

.result-block ul,
.result-block ol {
  padding-left: 22px;
}

.result-block code {
  padding: 2px 5px;
  font-family: "Cascadia Mono", "Consolas", monospace;
  background: var(--surface-soft);
  border-radius: 6px;
}

.result-block pre {
  overflow-x: auto;
  padding: 14px;
  background: #111827;
  border-radius: 14px;
}

.result-block pre code {
  color: #edf4ff;
  background: transparent;
}

.prompt-dock {
  width: min(100%, 1180px);
  margin: 0 auto;
  padding: 10px 8px 0;
}

.prompt-shell {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 10px;
  align-items: end;
  padding: 9px;
  background: color-mix(in srgb, var(--surface-solid) 92%, transparent);
  border: 1px solid color-mix(in srgb, var(--dataset-accent) 16%, var(--line));
  border-radius: 24px;
  box-shadow: var(--shadow);
  backdrop-filter: blur(20px);
}

.prompt-input {
  width: 100%;
  min-height: 48px;
  max-height: 180px;
  padding: 12px 14px;
  color: var(--text);
  line-height: 1.65;
  resize: none;
  background: transparent;
  border: 0;
  outline: none;
}

.prompt-input::placeholder {
  color: var(--muted-2);
}

.send-button {
  min-width: 86px;
  min-height: 48px;
  padding: 0 18px;
  color: #fff;
  font-weight: 900;
  background: linear-gradient(135deg, var(--dataset-accent), #22c7d7);
  border: 0;
  border-radius: 17px;
  box-shadow: 0 14px 30px
    color-mix(in srgb, var(--dataset-accent) 24%, transparent);
  transition:
    transform 0.18s ease,
    opacity 0.18s ease;
}

.send-button:hover:not(:disabled) {
  transform: translateY(-1px);
}

.send-button:disabled {
  cursor: not-allowed;
  opacity: 0.45;
}

/* ── 当前模型展示 + 功能开关栏 ── */
.prompt-controls {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-top: 8px;
  padding: 0 4px;
  flex-wrap: wrap;
}

.control-left {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.control-right {
  display: flex;
  align-items: center;
  gap: 8px;
}

/* Toggle 按钮（DeepSeek 深度思考风格） */
.toggle-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-height: 30px;
  padding: 3px 9px;
  color: var(--muted);
  font-size: 12px;
  font-weight: 700;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 8px;
  cursor: pointer;
  transition: all 0.2s ease;
  white-space: nowrap;
}

.toggle-btn:hover {
  border-color: color-mix(in srgb, var(--dataset-accent) 30%, var(--line));
}

.toggle-btn.active {
  color: var(--dataset-accent);
  background: var(--dataset-accent-soft);
  border-color: color-mix(in srgb, var(--dataset-accent) 40%, var(--line));
}

.toggle-btn:disabled {
  cursor: not-allowed;
  opacity: 0.45;
}

.toggle-icon {
  font-size: 13px;
  line-height: 1;
}

.toggle-label {
  font-size: 12px;
}

/* Toggle 轨道 + 滑块 */
.toggle-track {
  position: relative;
  display: inline-flex;
  width: 28px;
  height: 16px;
  background: color-mix(in srgb, var(--muted) 28%, var(--surface-soft));
  border-radius: 999px;
  transition: background 0.25s ease;
  margin-left: 2px;
}

.toggle-btn.active .toggle-track {
  background: var(--dataset-accent);
}

.toggle-thumb {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 12px;
  height: 12px;
  background: #fff;
  border-radius: 999px;
  box-shadow: 0 1px 4px rgba(0, 0, 0, 0.2);
  transition: transform 0.25s cubic-bezier(0.34, 1.56, 0.64, 1);
}

.toggle-btn.active .toggle-thumb {
  transform: translateX(12px);
}

/* 当前模型名称标识 */
.current-model-badge {
  padding: 5px 9px;
  color: var(--text);
  font-size: 11px;
  font-weight: 700;
  background: var(--surface-soft);
  border: 1px solid var(--line);
  border-radius: 6px;
  white-space: nowrap;
}

/* 答辩投屏字号：正文不再依赖 9–12px 的桌面密度，远距离也能直接读清。 */
.sidebar-actions button,
.sidebar-actions a {
  min-height: 42px;
  font-size: 14px;
}

.tree-folder-copy strong,
.tree-link,
.admin-overview-link {
  font-size: 14px;
}

.tree-folder-copy small,
.tree-qa-link small,
.dataset-copy small,
.history-copy small {
  font-size: 12px;
}

.tree-section-label,
.section-head,
.history-title,
.dataset-desc {
  font-size: 13px;
}

.welcome-panel h2 {
  font-size: clamp(24px, 2.25vw, 32px);
}

.welcome-desc {
  max-width: 820px;
  font-size: 14px;
  line-height: 1.65;
}

.example-card strong {
  font-size: 14px;
}

.example-card small,
.example-tag {
  font-size: 11px;
  line-height: 1.5;
}

.message-bubble,
.user-message,
.loading-card,
.error-message {
  font-size: 16px;
  line-height: 1.75;
}

.merged-table-header h3 {
  font-size: 19px;
}

.result-block,
.result-block table,
.explanation {
  font-size: 16px;
  line-height: 1.8;
}

.explanation h3 {
  font-size: 20px;
}

.prompt-input {
  font-size: 16px;
  line-height: 1.65;
}

.send-button,
.toggle-btn,
.toggle-label,
.current-model-badge {
  font-size: 14px;
}

::-webkit-scrollbar {
  width: 9px;
  height: 9px;
}

::-webkit-scrollbar-thumb {
  background: color-mix(in srgb, var(--dataset-accent) 24%, transparent);
  border-radius: 999px;
}

::-webkit-scrollbar-track {
  background: transparent;
}

@keyframes riseIn {
  from {
    opacity: 0;
    transform: translateY(8px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

@keyframes pulseDots {
  0%,
  80%,
  100% {
    opacity: 0.35;
    transform: scale(0.72);
  }
  40% {
    opacity: 1;
    transform: scale(1);
  }
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}

@media (max-width: 1280px) {
  #app {
    grid-template-columns: 280px minmax(720px, 1fr);
  }

  #app.sidebar-collapsed {
    grid-template-columns: 72px minmax(720px, 1fr);
  }

  .app-main {
    padding-right: 14px;
    padding-left: 20px;
  }

  .showcase-grid,
  .innovation-row {
    grid-template-columns: 1fr;
  }

  .innovation-row > * {
    border-right: 0;
    border-bottom: 1px solid var(--line);
  }

  .innovation-row > *:last-child {
    border-bottom: 0;
  }

  .example-card {
    min-height: 146px;
  }
}

@media (max-height: 780px) {
  .welcome-panel {
    padding-top: 8px;
  }

  .welcome-orb {
    width: 50px;
    height: 50px;
    margin-bottom: 5px;
    border-radius: 16px;
  }

  .welcome-panel h2 {
    margin-top: 3px;
    font-size: clamp(21px, 2.4vw, 28px);
  }

  .welcome-desc {
    line-height: 1.5;
  }

  .welcome-ontology-image {
    width: min(100%, 360px);
    max-height: none;
    margin: 6px 0 5px;
  }

  .example-card {
    min-height: 138px;
  }

  .example-card small {
    -webkit-line-clamp: 2;
  }

  .prompt-dock {
    padding: 6px 8px 0;
  }

  .prompt-shell {
    padding: 7px;
    border-radius: 18px;
  }

  .prompt-input {
    min-height: 42px;
    max-height: 132px;
    padding: 9px 12px;
    font-size: 14px;
    line-height: 1.5;
  }

  .send-button {
    min-width: 76px;
    min-height: 42px;
    padding: 0 15px;
    border-radius: 14px;
  }

  .prompt-controls {
    margin-top: 6px;
  }
}

@media (max-width: 900px) {
  #app {
    grid-template-columns: 220px minmax(0, 1fr);
  }

  #app.sidebar-collapsed {
    grid-template-columns: 64px minmax(0, 1fr);
  }

  .sidebar-collapse-toggle {
    top: 11px;
    right: 10px;
    width: 29px;
    height: 29px;
  }

  .app-sidebar {
    padding: 12px 8px;
  }

  .brand {
    gap: 8px;
    padding: 6px 7px 12px;
  }

  .brand-mark {
    width: 36px;
    height: 36px;
    flex-basis: 36px;
  }

  .brand-copy strong {
    font-size: 15px;
  }

  .app-main {
    padding: 12px 10px 14px;
  }

  .chat-scroll,
  .prompt-dock {
    padding-right: 2px;
    padding-left: 2px;
  }

  .example-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

/* 手机与竖屏平板查询体验：不保留桌面侧栏宽度，查询过程和结果占满可视区域。 */
@media (max-width: 860px) {
  html,
  body,
  #app {
    min-width: 0;
    max-width: 100%;
  }

  #app,
  #app.sidebar-collapsed {
    position: fixed;
    inset: 0;
    display: block;
    width: 100%;
    min-width: 0;
    height: 100%;
    padding: 0;
    overflow: hidden;
  }

  .page-emblem-corner {
    /* 手机端统一由工具栏展示校徽，避免与查询内容和滚动区叠加。 */
    display: none;
  }

  .app-sidebar {
    display: none;
  }

  .app-main {
    display: flex;
    flex-direction: column;
    align-items: stretch;
    justify-content: flex-start;
    width: 100%;
    height: 100vh;
    min-height: 100vh;
    height: 100dvh;
    min-height: 100dvh;
    grid-template-rows: auto minmax(0, 1fr) auto;
    padding: max(8px, env(safe-area-inset-top)) 8px max(8px, env(safe-area-inset-bottom));
    overflow: hidden;
  }

  .page-back {
    /* 抽屉菜单提供完整返回路径，手机端不再额外占用纵向空间。 */
    display: none;
  }

  .topbar {
    display: block;
    width: 100%;
    min-height: 0;
    margin: 0 0 6px;
    padding: 0;
  }

  .topbar.empty {
    display: none;
  }

  .mobile-global-toolbar,
  .topbar,
  .prompt-dock {
    flex: 0 0 auto;
  }

  .chat-scroll,
  .page-router-view {
    flex: 1 1 0;
    min-height: 0;
  }

  /* 每个内部页面共用的移动端页头：品牌和菜单在左，校徽独立在右。 */
  .mobile-global-toolbar {
    position: relative;
    z-index: 30;
    display: flex;
    align-items: center;
    justify-content: space-between;
    width: 100%;
    min-height: 54px;
    gap: 8px;
    margin: 0 0 6px;
    padding: 3px 0;
    pointer-events: auto;
  }

  .mobile-toolbar-leading,
  .mobile-toolbar-trailing {
    display: flex;
    align-items: center;
    gap: 8px;
  }

  .mobile-toolbar-leading {
    min-width: 0;
    flex: 1 1 auto;
  }

  .mobile-toolbar-trailing {
    flex: 0 0 auto;
  }

  .mobile-toolbar-leading,
  .mobile-toolbar-trailing,
  .mobile-navigation-trigger,
  .mobile-new-query-button,
  .mobile-brand-link {
    position: relative;
    z-index: 1;
    pointer-events: auto;
  }

  .mobile-brand-link {
    display: inline-flex;
    min-width: 0;
    align-items: center;
    gap: 7px;
    color: var(--text);
    text-decoration: none;
  }

  .mobile-brand-link > img {
    /* 直接沿用桌面端的原始 FQMA SVG，不再套一层渐变边框。 */
    width: 44px;
    height: 44px;
    flex: 0 0 44px;
    padding: 0;
    object-fit: contain;
    background: transparent;
    border: 0;
    border-radius: 0;
    box-shadow: none;
    filter: drop-shadow(0 8px 12px rgba(45, 86, 177, 0.22));
  }

  .mobile-brand-link > span {
    display: grid;
    min-width: 0;
    gap: 1px;
  }

  .mobile-brand-link strong,
  .mobile-brand-link small {
    display: block;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .mobile-brand-link strong {
    color: var(--text);
    font-size: 15px;
    line-height: 1.1;
  }

  .mobile-brand-link small {
    color: var(--muted);
    font-size: 10px;
    line-height: 1.1;
  }

  .mobile-new-query-button,
  .mobile-navigation-trigger {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    min-height: 44px;
    flex: 0 0 auto;
    touch-action: manipulation;
    -webkit-tap-highlight-color: transparent;
  }

  .mobile-new-query-button {
    gap: 3px;
    min-width: 64px;
    padding: 0 10px;
    color: #fff;
    font-size: 13px;
    font-weight: 800;
    white-space: nowrap;
    background: linear-gradient(135deg, var(--dataset-accent), #22c7d7);
    border: 0;
    border-radius: 12px;
    box-shadow: 0 7px 16px color-mix(in srgb, var(--dataset-accent) 20%, transparent);
  }

  .mobile-navigation-trigger {
    min-width: 58px;
    gap: 4px;
    padding: 0 10px;
    color: var(--dataset-accent);
    font-size: 13px;
    font-weight: 900;
    background: var(--surface-solid);
    border: 1px solid color-mix(in srgb, var(--dataset-accent) 28%, var(--line));
    border-radius: 12px;
    box-shadow: 0 7px 16px color-mix(in srgb, var(--dataset-accent) 10%, transparent);
  }

  .mobile-navigation-trigger > span:first-child {
    font-size: 18px;
    line-height: 1;
  }

  .mobile-navigation-trigger[aria-expanded="true"] {
    color: #fff;
    background: var(--dataset-accent);
  }

  .mobile-header-emblem {
    display: block;
    width: 38px;
    height: 38px;
    flex: 0 0 38px;
    object-fit: contain;
    pointer-events: none;
    filter: drop-shadow(0 4px 8px rgba(30, 77, 60, 0.14));
  }

  .mobile-nav-overlay {
    position: fixed;
    z-index: 500;
    display: flex;
    align-items: stretch;
    justify-content: flex-start;
    inset: 0;
    padding: max(8px, env(safe-area-inset-top)) 8px max(8px, env(safe-area-inset-bottom));
    background: rgba(15, 27, 48, 0.34);
    backdrop-filter: blur(5px);
  }

  .mobile-nav-drawer {
    display: grid;
    grid-template-rows: auto minmax(0, 1fr) auto;
    width: min(100%, 420px);
    max-height: 100%;
    overflow: hidden;
    background: color-mix(in srgb, var(--surface-solid) 96%, transparent);
    border: 1px solid color-mix(in srgb, var(--line) 82%, #fff);
    border-radius: 22px;
    box-shadow: 0 22px 54px rgba(23, 43, 75, 0.26);
  }

  .mobile-nav-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    min-height: 68px;
    padding: 12px 14px;
    background: linear-gradient(135deg, color-mix(in srgb, var(--dataset-accent) 10%, var(--surface-solid)), var(--surface-solid));
    border-bottom: 1px solid var(--line);
  }

  .mobile-nav-brand {
    display: flex;
    min-width: 0;
    align-items: center;
    gap: 10px;
  }

  .mobile-nav-brand img {
    width: 38px;
    height: 38px;
    padding: 7px;
    object-fit: contain;
    background: linear-gradient(135deg, var(--dataset-accent), #22c7d7);
    border-radius: 12px;
  }

  .mobile-nav-brand div,
  .mobile-nav-brand strong,
  .mobile-nav-brand small {
    min-width: 0;
  }

  .mobile-nav-brand strong,
  .mobile-nav-brand small {
    display: block;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .mobile-nav-brand strong {
    color: var(--text);
    font-size: 16px;
  }

  .mobile-nav-brand small {
    margin-top: 3px;
    color: var(--muted);
    font-size: 11px;
  }

  .mobile-nav-close {
    display: grid;
    width: 42px;
    height: 42px;
    flex: 0 0 42px;
    place-items: center;
    padding: 0;
    color: var(--muted);
    font-size: 25px;
    line-height: 1;
    background: var(--surface-solid);
    border: 1px solid var(--line);
    border-radius: 12px;
    touch-action: manipulation;
  }

  .mobile-nav-scroll {
    min-height: 0;
    overflow-y: auto;
    padding: 12px 14px 18px;
    overscroll-behavior: contain;
    -webkit-overflow-scrolling: touch;
  }

  .mobile-nav-primary {
    display: grid;
    gap: 8px;
  }

  .mobile-nav-primary a,
  .mobile-nav-primary button {
    display: grid;
    grid-template-columns: 32px minmax(0, 1fr);
    width: 100%;
    min-height: 58px;
    gap: 10px;
    align-items: center;
    padding: 9px 11px;
    color: var(--text);
    text-align: left;
    text-decoration: none;
    background: var(--surface-soft);
    border: 1px solid var(--line);
    border-radius: 14px;
    touch-action: manipulation;
  }

  .mobile-nav-primary a > span,
  .mobile-nav-primary button > span {
    display: grid;
    width: 32px;
    height: 32px;
    place-items: center;
    color: #fff;
    font-size: 18px;
    font-weight: 900;
    background: linear-gradient(135deg, var(--dataset-accent), #22c7d7);
    border-radius: 10px;
  }

  .mobile-nav-primary strong,
  .mobile-nav-primary small {
    display: block;
  }

  .mobile-nav-primary strong {
    font-size: 14px;
  }

  .mobile-nav-primary small {
    margin-top: 3px;
    color: var(--muted);
    font-size: 11px;
  }

  .mobile-nav-section {
    margin-top: 18px;
  }

  .mobile-nav-section-title {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 8px;
    margin: 0 2px 9px;
  }

  .mobile-nav-section-title > span {
    color: var(--text);
    font-size: 15px;
    font-weight: 900;
  }

  .mobile-nav-section-title > small {
    overflow: hidden;
    color: var(--muted);
    font-size: 11px;
    text-align: right;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  /* 管理员菜单保留领域内全部入口；两列排布减少手机纵向滚动。 */
  .mobile-admin-link-list {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 8px;
  }

  .mobile-admin-link-list a {
    display: flex;
    min-width: 0;
    min-height: 44px;
    gap: 7px;
    align-items: center;
    padding: 0 9px;
    color: var(--text);
    font-size: 12px;
    font-weight: 800;
    text-decoration: none;
    white-space: nowrap;
    background: var(--surface-soft);
    border: 1px solid var(--line);
    border-radius: 12px;
    touch-action: manipulation;
  }

  .mobile-admin-link-list a.router-link-active {
    color: var(--dataset-accent);
    background: color-mix(in srgb, var(--dataset-accent) 10%, var(--surface-solid));
    border-color: color-mix(in srgb, var(--dataset-accent) 38%, var(--line));
  }

  .mobile-admin-link-list a > span {
    display: grid;
    width: 20px;
    height: 20px;
    flex: 0 0 20px;
    place-items: center;
    color: var(--dataset-accent);
    font-size: 15px;
  }

  .mobile-dataset-list {
    display: grid;
    gap: 8px;
  }

  .mobile-dataset-list > button {
    display: grid;
    grid-template-columns: 40px minmax(0, 1fr) auto;
    width: 100%;
    min-height: 58px;
    gap: 10px;
    align-items: center;
    padding: 9px 10px;
    color: var(--text);
    text-align: left;
    background: var(--surface-soft);
    border: 1px solid var(--line);
    border-radius: 14px;
    touch-action: manipulation;
  }

  .mobile-dataset-list > button.active {
    background: color-mix(in srgb, var(--dataset-accent) 10%, var(--surface-solid));
    border-color: color-mix(in srgb, var(--dataset-accent) 42%, var(--line));
  }

  .mobile-dataset-list img {
    width: 40px;
    height: 40px;
    padding: 7px;
    object-fit: contain;
    background: linear-gradient(135deg, var(--dataset-accent), #22c7d7);
    border-radius: 12px;
  }

  .mobile-dataset-list span {
    min-width: 0;
  }

  .mobile-dataset-list strong,
  .mobile-dataset-list small {
    display: block;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .mobile-dataset-list strong {
    font-size: 14px;
  }

  .mobile-dataset-list small {
    margin-top: 3px;
    color: var(--muted);
    font-size: 11px;
  }

  .mobile-dataset-list b {
    padding: 4px 7px;
    color: var(--dataset-accent);
    font-size: 10px;
    background: var(--surface-solid);
    border: 1px solid color-mix(in srgb, var(--dataset-accent) 22%, var(--line));
    border-radius: 999px;
  }

  .mobile-history-title > button {
    min-height: 34px;
    padding: 0 9px;
    color: var(--danger);
    font-size: 12px;
    font-weight: 800;
    background: transparent;
    border: 1px solid color-mix(in srgb, var(--danger) 24%, var(--line));
    border-radius: 9px;
    touch-action: manipulation;
  }

  .mobile-history-empty {
    padding: 14px;
    color: var(--muted);
    font-size: 12px;
    line-height: 1.65;
    background: var(--surface-soft);
    border: 1px dashed var(--line);
    border-radius: 13px;
  }

  .mobile-history-list {
    display: grid;
    gap: 8px;
  }

  .mobile-history-item {
    display: grid;
    grid-template-columns: 8px minmax(0, 1fr);
    width: 100%;
    min-height: 61px;
    gap: 9px;
    align-items: start;
    padding: 10px 11px;
    color: var(--text);
    text-align: left;
    background: var(--surface-soft);
    border: 1px solid var(--line);
    border-radius: 13px;
    touch-action: manipulation;
  }

  .mobile-history-item.active {
    background: color-mix(in srgb, var(--dataset-accent) 10%, var(--surface-solid));
    border-color: color-mix(in srgb, var(--dataset-accent) 42%, var(--line));
  }

  .mobile-history-dot {
    width: 7px;
    height: 7px;
    margin-top: 6px;
    background: var(--dataset-accent);
    border-radius: 50%;
  }

  .mobile-history-item strong,
  .mobile-history-item small {
    display: block;
  }

  .mobile-history-item strong {
    overflow: hidden;
    font-size: 13px;
    line-height: 1.45;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .mobile-history-item small {
    margin-top: 3px;
    color: var(--muted);
    font-size: 11px;
  }

  .mobile-nav-account {
    display: grid;
    gap: 9px;
    padding: 11px 14px calc(11px + env(safe-area-inset-bottom));
    background: color-mix(in srgb, var(--surface-solid) 96%, var(--surface-soft));
    border-top: 1px solid var(--line);
  }

  .mobile-theme-button,
  .mobile-account-actions button {
    min-height: 42px;
    border-radius: 11px;
    touch-action: manipulation;
  }

  .mobile-theme-button {
    display: flex;
    align-items: center;
    justify-content: space-between;
    width: 100%;
    padding: 0 12px;
    color: var(--muted);
    font-size: 13px;
    font-weight: 800;
    background: var(--surface-soft);
    border: 1px solid var(--line);
  }

  .mobile-theme-button > span:last-child {
    color: var(--dataset-accent);
    font-size: 18px;
  }

  .mobile-user-summary {
    display: flex;
    align-items: center;
    gap: 9px;
    min-width: 0;
  }

  .mobile-user-summary > span:last-child {
    display: grid;
    min-width: 0;
    gap: 2px;
  }

  .mobile-user-summary strong,
  .mobile-user-summary small {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .mobile-user-summary strong {
    font-size: 13px;
  }

  .mobile-user-summary small {
    color: var(--muted);
    font-size: 11px;
  }

  .mobile-account-actions {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 8px;
  }

  .mobile-account-actions button {
    padding: 0 9px;
    color: var(--dataset-accent);
    font-size: 13px;
    font-weight: 800;
    background: var(--surface-solid);
    border: 1px solid color-mix(in srgb, var(--dataset-accent) 28%, var(--line));
  }

  .mobile-account-actions .mobile-logout-button {
    color: var(--danger);
    border-color: color-mix(in srgb, var(--danger) 30%, var(--line));
  }

  .mobile-nav-enter-active,
  .mobile-nav-leave-active {
    transition: opacity 0.2s ease;
  }

  .mobile-nav-enter-from,
  .mobile-nav-leave-to {
    opacity: 0;
  }

  .mobile-nav-enter-active .mobile-nav-drawer,
  .mobile-nav-leave-active .mobile-nav-drawer {
    transition: transform 0.24s ease;
  }

  .mobile-nav-enter-from .mobile-nav-drawer,
  .mobile-nav-leave-to .mobile-nav-drawer {
    transform: translateX(-28px);
  }

  .chat-scroll {
    padding: 0 0 12px;
    scrollbar-gutter: auto;
  }

  .chat-container {
    width: 100%;
    min-width: 0;
  }

  .welcome-panel {
    min-height: 0;
    padding: 12px 2px 16px;
  }

  .welcome-orb {
    width: 48px;
    height: 48px;
    margin-bottom: 6px;
    border-radius: 16px;
  }

  .welcome-panel h2 {
    margin-top: 4px;
    font-size: clamp(22px, 7vw, 28px);
  }

  .welcome-desc {
    font-size: 13px;
    line-height: 1.55;
  }

  .welcome-ontology-image {
    width: min(100%, 340px);
    margin: 8px 0;
  }

  .example-grid {
    grid-template-columns: 1fr;
    gap: 9px;
  }

  .example-card {
    min-height: 0;
    padding: 12px;
    border-radius: 15px;
  }

  .example-card small {
    -webkit-line-clamp: 2;
  }

  .message-row {
    align-items: flex-start;
    gap: 8px;
    margin: 10px 0;
  }

  .avatar {
    width: 34px;
    height: 34px;
    flex-basis: 34px;
    border-radius: 12px;
  }

  .agent-stack {
    width: auto;
    min-width: 0;
    flex: 1 1 auto;
  }

  .message-bubble {
    width: 100%;
    max-width: none;
    padding: 13px;
    border-radius: 16px;
  }

  .user-message {
    width: auto;
    max-width: calc(100% - 42px);
    padding: 12px 14px;
  }

  .result-audit-banner {
    padding: 11px;
    margin-bottom: 12px;
  }

  .result-audit-modes {
    gap: 6px;
    font-size: 13px;
  }

  .result-audit-banner p,
  .query-failure-notice span {
    font-size: 12px;
  }

  .query-failure-notice {
    grid-template-columns: 1fr;
    gap: 6px;
    padding: 10px;
  }

  .query-failure-notice strong,
  .query-failure-notice span,
  .query-failure-notice code {
    grid-column: 1;
    grid-row: auto;
  }

  .query-failure-notice code {
    width: fit-content;
  }

  .merged-table-section {
    margin-bottom: 13px;
  }

  .merged-table-header {
    gap: 8px;
  }

  .merged-table-header h3 {
    font-size: 16px;
  }

  .download-btn {
    flex: 0 0 auto;
    white-space: nowrap;
  }

  .result-block {
    padding-bottom: 6px;
    font-size: 14px;
    overflow-x: auto;
    overflow-y: visible;
    -webkit-overflow-scrolling: touch;
    overscroll-behavior-x: contain;
    scrollbar-color: color-mix(in srgb, var(--dataset-accent) 45%, transparent) transparent;
  }

  .result-block table {
    /* 手机上保留表格列宽，用左右轻扫代替把长通路逐字压成竖排。 */
    width: max-content;
    min-width: 100%;
    margin: 8px 0;
    table-layout: auto;
  }

  .result-block th,
  .result-block td {
    min-width: 116px;
    max-width: 280px;
    padding: 9px;
    white-space: normal;
    overflow-wrap: break-word;
    word-break: normal;
    line-height: 1.55;
  }

  .result-block th:last-child,
  .result-block td:last-child {
    min-width: 280px;
    max-width: 420px;
  }

  .result-block pre {
    padding: 11px;
    border-radius: 10px;
  }

  .prompt-dock {
    width: 100%;
    padding: 7px 0 0;
  }

  .prompt-shell {
    grid-template-columns: minmax(0, 1fr) 70px;
    gap: 7px;
    min-height: 58px;
    max-height: 122px;
    padding: 7px;
    border-radius: 18px;
  }

  .prompt-input {
    height: 43px;
    min-height: 43px;
    max-height: 104px;
    padding: 10px 11px;
    font-size: 15px;
    line-height: 1.5;
    overflow-y: auto;
  }

  .send-button {
    min-width: 70px;
    min-height: 43px;
    padding: 0 8px;
    font-size: 14px;
    border-radius: 13px;
  }

  .prompt-controls {
    align-items: center;
    gap: 6px;
    margin-top: 6px;
    padding: 0 2px;
  }

  .control-left {
    gap: 6px;
  }

  .control-right {
    min-width: 0;
    margin-left: auto;
  }

  .toggle-btn {
    min-height: 34px;
    padding: 3px 8px;
    font-size: 12px;
  }

  .current-model-badge {
    display: block;
    max-width: 164px;
    overflow: hidden;
    font-size: 11px;
    text-overflow: ellipsis;
  }

  @media (max-width: 370px) {
    .mobile-global-toolbar,
    .mobile-toolbar-leading,
    .mobile-toolbar-trailing {
      gap: 5px;
    }

    .mobile-brand-link > span,
    .mobile-navigation-trigger > span:last-child {
      display: none;
    }

    .mobile-navigation-trigger,
    .mobile-new-query-button {
      min-width: 42px;
      padding: 0 8px;
    }

    .mobile-new-query-button > span:last-child {
      display: none;
    }

    .mobile-admin-link-list {
      grid-template-columns: 1fr;
    }
  }
}
</style>
