import unittest

from deployment.wema.vertex import BIND, TARGET, MODEL, configure


class VertexSettings(unittest.TestCase):
    def test_dedicated_worker_only(self):
        with self.assertRaises(RuntimeError):
            configure({'AGENT_NAME': 'shared'}, [])

    def test_preserve_voice_and_mount_once(self):
        env = {'AGENT_NAME': 'sales-girl-agent-en-wema-exact',
               'WEMA_SPEECH_PROFILE': 'dual', 'LLM_PROVIDER': 'qwen',
               'GOOGLE_LLM_BACKUP_MODEL_EN': 'old', 'QWEN_LLM_API_KEY': 'private'}
        binds = ['/host:/app/main.py:ro']
        configure(env, binds)
        probe = configure(env, binds)
        self.assertEqual(binds, ['/host:/app/main.py:ro', BIND])
        self.assertEqual(env['WEMA_SPEECH_PROFILE'], 'dual')
        self.assertEqual(env['LLM_PROVIDER'], 'google')
        self.assertEqual(probe['GOOGLE_CLOUD_LOCATION'], 'global')
        self.assertNotIn('QWEN_LLM_API_KEY', probe)
        for suffix in ('DEFAULT', 'EN', 'FR'):
            self.assertEqual(env['GOOGLE_LLM_MODEL_' + suffix], MODEL)
            self.assertEqual(env['GOOGLE_LLM_BACKUP_MODEL_' + suffix], MODEL)

    def test_reject_conflicting_mount(self):
        with self.assertRaises(RuntimeError):
            configure({'AGENT_NAME': 'sales-girl-agent-en-wema-exact'},
                      [f'/other:{TARGET}:ro'])
