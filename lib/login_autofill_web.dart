import 'dart:html' as html;
import 'dart:ui_web' as ui_web;
import 'package:flutter/material.dart';

int _loginViewCounter = 0;

class LoginAutofillFields extends StatefulWidget {
  final TextEditingController email;
  final TextEditingController password;
  final bool obscure;
  final VoidCallback onToggleObscure;
  final VoidCallback onSubmit;

  const LoginAutofillFields({
    super.key,
    required this.email,
    required this.password,
    required this.obscure,
    required this.onToggleObscure,
    required this.onSubmit,
  });

  @override
  State<LoginAutofillFields> createState() => _LoginAutofillFieldsState();
}

class _LoginAutofillFieldsState extends State<LoginAutofillFields> {
  late final String _viewType;
  html.InputElement? _emailInput;
  html.InputElement? _passwordInput;

  @override
  void initState() {
    super.initState();
    _viewType = 'digitechified-login-autofill-${_loginViewCounter++}';
    ui_web.platformViewRegistry.registerViewFactory(_viewType, (int viewId) {
      final root = html.DivElement()
        ..style.width = '100%'
        ..style.height = '124px'
        ..style.overflow = 'visible';

      final form = html.FormElement()
        ..name = 'digitechified-business-manager-login'
        ..method = 'post'
        ..autocomplete = 'on'
        ..style.width = '100%'
        ..style.margin = '0'
        ..style.padding = '0';

      final email = html.InputElement()
        ..id = 'username'
        ..name = 'username'
        ..type = 'text'
        ..autocomplete = 'username'
        ..placeholder = 'Login ID'
        ..spellcheck = false
        ..autocapitalize = 'off';
      email.setAttribute('aria-label', 'Login ID');
      email.style.cssText = _inputCss();

      final passwordWrap = html.DivElement()
        ..style.position = 'relative'
        ..style.width = '100%'
        ..style.marginTop = '12px';

      final password = html.InputElement()
        ..id = 'password'
        ..name = 'password'
        ..type = 'password'
        ..autocomplete = 'current-password'
        ..placeholder = 'Password';
      password.setAttribute('aria-label', 'Password');
      password.style.cssText = '${_inputCss()}padding-right:52px;';

      final toggle = html.ButtonElement()
        ..type = 'button'
        ..text = 'Show'
        ..title = 'Show or hide password'
        ..style.cssText = 'position:absolute;right:8px;top:8px;height:40px;border:0;background:transparent;color:#17233d;font:13px Arial;cursor:pointer;';
      toggle.onClick.listen((_) {
        final showing = password.type == 'text';
        password.type = showing ? 'password' : 'text';
        toggle.text = showing ? 'Show' : 'Hide';
      });

      passwordWrap.children.addAll([password, toggle]);
      form.children.addAll([email, passwordWrap]);
      root.children.add(form);

      email.onInput.listen((_) => widget.email.value = TextEditingValue(
        text: email.value ?? '',
        selection: TextSelection.collapsed(offset: (email.value ?? '').length),
      ));
      password.onInput.listen((_) => widget.password.value = TextEditingValue(
        text: password.value ?? '',
        selection: TextSelection.collapsed(offset: (password.value ?? '').length),
      ));
      form.onSubmit.listen((event) {
        event.preventDefault();
        widget.email.text = email.value ?? '';
        widget.password.text = password.value ?? '';
        widget.onSubmit();
      });

      _emailInput = email;
      _passwordInput = password;
      return root;
    });
  }

  String _inputCss() => 'display:block;width:100%;height:56px;box-sizing:border-box;'
      'border:1px solid #e5e1d8;border-radius:12px;padding:0 14px;'
      'font:16px Roboto,Arial,sans-serif;color:#171717;background:#fff;'
      'outline:none;';

  @override
  void didUpdateWidget(covariant LoginAutofillFields oldWidget) {
    super.didUpdateWidget(oldWidget);
    final email = _emailInput;
    final password = _passwordInput;
    if (email != null && email.value != widget.email.text) {
      email.value = widget.email.text;
    }
    if (password != null && password.value != widget.password.text) {
      password.value = widget.password.text;
    }
    if (password != null) {
      password.type = widget.obscure ? 'password' : 'text';
    }
  }

  @override
  Widget build(BuildContext context) => SizedBox(
    width: double.infinity,
    height: 124,
    child: HtmlElementView(viewType: _viewType),
  );
}
