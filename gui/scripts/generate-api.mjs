import { writeFile } from 'node:fs/promises'
import openapiTS, { astToString, COMMENT_HEADER } from 'openapi-typescript'
import ts from 'typescript'

const spec = new URL('../../api/openapi.yaml', import.meta.url)
const output = new URL('../src/types/api.generated.ts', import.meta.url)
// 只处理 MPDB 上传表单；JSON 字符串和下载响应保持生成器的原有行为。
const isUpload = path => /^#\/components\/schemas\/Body_[^/]+_mpdb_projects_/.test(path ?? '')
const nodes = await openapiTS(spec, {
  transform(schema, { path }) {
    if (isUpload(path) && schema.type === 'string' && schema.format === 'binary')
      return ts.factory.createTypeReferenceNode('Blob')
  },
  transformProperty(property, schema, { path, ctx }) {
    if (!isUpload(path) || !('default' in schema) || property.questionToken) return
    const parent = ctx.resolve(path.slice(0, path.lastIndexOf('/')))
    if (parent && !parent.required?.includes(property.name.text))
      return ts.factory.updatePropertySignature(property, property.modifiers, property.name,
        ts.factory.createToken(ts.SyntaxKind.QuestionToken), property.type)
  },
})
await writeFile(output, COMMENT_HEADER + astToString(nodes))
