# LinRen 终端 1.1.0 R8 规则
# 仅收缩未使用的第三方/内置组件类；应用自身类整体保留，避免反射/桥接风险。
-keep class com.linren.terminal.** { *; }

# WebView JS 桥（LinRenHost 等）
-keepclassmembers class * {
    @android.webkit.JavascriptInterface <methods>;
}
-keepattributes JavascriptInterface, *Annotation*, InnerClasses, Signature, EnclosingMethod

# kotlinx.serialization（ai-elements 持久化模型）
-keepclassmembers @kotlinx.serialization.Serializable class dev.ai.elements.** {
    *** Companion;
    kotlinx.serialization.KSerializer serializer(...);
}
-keep,includedescriptorclasses class dev.ai.elements.**$$serializer { *; }

# OkHttp / Okio 可选平台类
-dontwarn okhttp3.internal.platform.**
-dontwarn org.conscrypt.**
-dontwarn org.bouncycastle.**
-dontwarn org.openjsse.**
-dontwarn java.lang.invoke.**
-dontwarn javax.annotation.**
