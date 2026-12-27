# SPDX-License-Identifier: GPL-2.0-only
ui_compiler = find_program('glib-compile-resources')
ui_recipe = files('../../packaging/ui_build.py')
ui_config = configure_file(output: 'ui-config.json',
  input: [ui_recipe, files('meson.build', '../../meson.build', '../../packaging/build_proof.py')],
  command: [py, '-IB', ui_recipe, 'configuration', ui_compiler.full_path()], capture: true)

# Always check the source bytes. The producer compiles only if its proof fails.
ui_product = custom_target('ui-resources',
  input: [files('resources.xml', 'components/panel.ui', 'shell/frame.ui', 'shell/navigation.ui', 'shell/footer.ui'), ui_config],
  output: ['openblaster-ui.gresource', 'ui-proof.json'],
  command: [py, '-IB', ui_recipe, 'build', meson.project_build_root(), ui_compiler.full_path()],
  build_always_stale: true)
