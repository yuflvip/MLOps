import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import * as Vue from 'vue'
import { parse, compileTemplate } from 'vue/compiler-sfc'
import { createRouter, createMemoryHistory } from 'vue-router'

function layoutRender() {
  const filename = new URL('../src/app/layouts/MainLayout.vue', import.meta.url)
  const { descriptor } = parse(readFileSync(filename, 'utf8'))
  const { code, errors } = compileTemplate({ source: descriptor.template.content, filename: filename.pathname, id: 'navigation-regression' })
  assert.deepEqual(errors, [])
  // Exercise the real layout template with Vue's transition state machine.
  // CSS animation is omitted by using BaseTransition in the host renderer.
  const executable = code.replace(/import \{([^}]+)\} from ["']vue["']/g, (_, imports) =>
    `const {${imports.replace(/\bas\b/g, ':')}} = Vue`)
    .replace('export function render', 'function render') + '\nreturn render'
  return new Function('Vue', executable)({ ...Vue, Transition: Vue.BaseTransition })
}

function hostRenderer() {
  function detach(node) {
    if (node.parent) {
      const index = node.parent.children.indexOf(node)
      if (index >= 0) node.parent.children.splice(index, 1)
    }
  }
  const node = (kind, text = '') => ({ kind, text, children: [], parent: null })
  return Vue.createRenderer({
    createElement: type => node(type),
    createText: text => node('#text', text),
    createComment: text => node('#comment', text),
    setText: (element, text) => { element.text = text },
    setElementText: (element, text) => { element.text = text; element.children = [] },
    parentNode: element => element.parent,
    nextSibling: element => element.parent?.children[element.parent.children.indexOf(element) + 1] || null,
    insert(element, parent, anchor = null) {
      detach(element); element.parent = parent
      const index = anchor ? parent.children.indexOf(anchor) : -1
      if (index < 0) parent.children.push(element)
      else parent.children.splice(index, 0, element)
    },
    remove: detach,
    patchProp() {},
  })
}

function content(node) {
  return node.kind === '#comment' ? '' : node.text + node.children.map(content).join('')
}

test('menu navigation remains visible after visiting pages with multiple roots', async () => {
  const single = name => ({ render: () => Vue.h('div', name) })
  const fragments = { render: () => [Vue.h('header', '权重包管理'), Vue.h('section', '权重包列表')] }
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/models', component: single('模型仓库') },
    { path: '/packages', component: fragments },
    { path: '/projects', component: single('模型族管理') },
  ] })
  const warnings = []
  const app = hostRenderer().createApp({ render: layoutRender() })
  app.config.warnHandler = message => warnings.push(message)
  app.component('AppHeader', { render: () => Vue.h('header') })
  app.component('AppSidebar', { render: () => Vue.h('nav') })
  app.use(router)
  await router.push('/models'); await router.isReady()
  const root = { kind: 'root', text: '', children: [], parent: null }
  app.mount(root)
  try {
    for (const [path, title] of [
      ['/packages', '权重包管理'], ['/models', '模型仓库'], ['/projects', '模型族管理'],
      ['/packages', '权重包管理'], ['/projects', '模型族管理'], ['/models', '模型仓库'],
    ]) {
      await router.push(path); await Vue.nextTick(); await Vue.nextTick()
      assert.ok(content(root).includes(title), `Blank or stale page after navigating to ${path}: ${content(root)}`)
    }
    assert.ok(!warnings.some(message => message.includes('non-element root node')), warnings.join('\n'))
  } finally { app.unmount() }
})
