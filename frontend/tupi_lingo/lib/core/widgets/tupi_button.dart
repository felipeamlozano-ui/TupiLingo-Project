import 'package:flutter/material.dart';

class TupiButton extends StatelessWidget {
  final String text;
  final VoidCallback? onPressed;
  final bool isLoading;
  final IconData? icon;
  final Color backgroundColor;
  final Color foregroundColor;
  final double height;
  final double borderRadius;
  final double elevation;

  const TupiButton({
    super.key,
    required this.text,
    required this.onPressed,
    this.isLoading = false,
    this.icon,
    this.backgroundColor = const Color(0xFF0E5D4E),
    this.foregroundColor = Colors.white,
    this.height = 52.0,
    this.borderRadius = 16.0,
    this.elevation = 0.0,
  });

  @override
  Widget build(BuildContext context) {
    final effectiveMinHeight = height < 48.0 ? 48.0 : height;
    return Semantics(
      button: true,
      enabled: !isLoading && onPressed != null,
      label: text,
      child: ConstrainedBox(
        constraints: BoxConstraints(minHeight: effectiveMinHeight),
        child: ElevatedButton(
          onPressed: isLoading ? null : onPressed,
          style: ElevatedButton.styleFrom(
            backgroundColor: backgroundColor,
            foregroundColor: foregroundColor,
            elevation: elevation,
            minimumSize: Size(48, effectiveMinHeight),
            shape: RoundedRectangleBorder(
              borderRadius: BorderRadius.circular(borderRadius),
            ),
            padding: const EdgeInsets.symmetric(horizontal: 20, vertical: 12),
          ),
          child: isLoading
              ? SizedBox(
                  width: 22,
                  height: 22,
                  child: CircularProgressIndicator(
                    color: foregroundColor,
                    strokeWidth: 2.2,
                  ),
                )
              : Row(
                  mainAxisAlignment: MainAxisAlignment.center,
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    if (icon != null) ...[
                      Icon(icon, size: 20, color: foregroundColor),
                      const SizedBox(width: 8),
                    ],
                    Flexible(
                      child: Text(
                        text,
                        textAlign: TextAlign.center,
                        style: TextStyle(
                          fontSize: 16,
                          fontWeight: FontWeight.bold,
                          color: foregroundColor,
                        ),
                      ),
                    ),
                  ],
                ),
        ),
      ),
    );
  }
}
