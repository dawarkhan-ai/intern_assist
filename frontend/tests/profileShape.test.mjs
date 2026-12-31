import test from 'node:test'
import assert from 'node:assert/strict'
import { emptyProfile, normalizeProfile, profileFromResume } from '../src/components/profileShape.ts'

test('resume autofill preserves existing values when the resume omits them', () => {
  const draft = emptyProfile()
  draft.personal_information.city = 'Pune'
  draft.application_answers = { 'Expected salary': 'Discuss later' }
  draft.summary = 'Existing summary'
  const result = profileFromResume({
    personal_information: { full_name: 'Example Candidate', city: '' },
    skills: ['Python'],
  }, draft)
  assert.equal(result.personal_information.full_name, 'Example Candidate')
  assert.equal(result.personal_information.city, 'Pune')
  assert.equal(result.summary, 'Existing summary')
  assert.deepEqual(result.application_answers, draft.application_answers)
  assert.deepEqual(result.skills, ['Python'])
  assert.equal(draft.personal_information.full_name, '')
})

test('normalization accepts alternate project field names and technology strings', () => {
  const result = normalizeProfile({
    projects: [{ title: 'Planner', tech_stack: 'React, TypeScript' }],
  })
  assert.equal(result.projects[0].name, 'Planner')
  assert.deepEqual(result.projects[0].technologies, ['React', 'TypeScript'])
})

test('normalization reads summary from personal_information fallback', () => {
  const result = normalizeProfile({
    personal_information: { full_name: 'Example', summary: 'Nested summary' },
  })
  assert.equal(result.summary, 'Nested summary')
})
