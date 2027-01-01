package io.github.ruderigo.firefly.net

import android.content.Context
import android.content.pm.PackageInfo
import android.content.pm.PackageManager
import android.os.Build
import java.io.File
import java.security.MessageDigest

/**
 * Is this file FireFly, signed with this app's own key? Asked of a file in the app's own storage
 * (nothing else can change it there), before Android's installer gets that same file.
 */
object ApkCheck {
    /** OURS; OTHER: another app, or another key; UNKNOWN: Android couldn't read it. */
    enum class Result { OURS, OTHER, UNKNOWN }

    /** An app: its name for Android, and the SHA-256 of each certificate it's signed with. */
    data class Signed(val name: String?, val by: Set<String>)

    fun compare(here: Signed, file: Signed?): Result = when {
        file == null || file.name == null || here.by.isEmpty() -> Result.UNKNOWN
        file.name != here.name -> Result.OTHER
        file.by.isEmpty() -> Result.UNKNOWN
        file.by == here.by -> Result.OURS
        else -> Result.OTHER
    }

    fun of(ctx: Context, apk: File): Result {
        val pm = ctx.packageManager
        return compare(
            runCatching { signed(pm.getPackageInfo(ctx.packageName, FLAGS)) }.getOrElse { Signed(ctx.packageName, emptySet()) },
            runCatching { pm.getPackageArchiveInfo(apk.path, FLAGS)?.let { signed(it) } }.getOrNull())
    }

    // Both: Android 9 and 10 read a file's certificates only when asked the older way too.
    @Suppress("DEPRECATION")
    private val FLAGS = PackageManager.GET_SIGNATURES or
        (if (Build.VERSION.SDK_INT >= 28) PackageManager.GET_SIGNING_CERTIFICATES else 0)

    @Suppress("DEPRECATION")
    private fun signed(p: PackageInfo): Signed {
        val certificates = (if (Build.VERSION.SDK_INT >= 28) p.signingInfo?.apkContentsSigners else null) ?: p.signatures
        return Signed(p.packageName, certificates.orEmpty().mapNotNull { it?.toByteArray() }.map { c ->
            MessageDigest.getInstance("SHA-256").digest(c).joinToString("") { "%02x".format(it) }
        }.toSet())
    }
}
