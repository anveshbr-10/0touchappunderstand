/**
 * AppExplorer.kt
 *
 * Autonomous exploration loop for the "Zero-Touch App Understanding" pipeline.
 * Runs as an Android Instrumented Test (androidx.test.uiautomator).
 *
 * SAFETY MODEL (this may run on a personal phone -- see SAFETY.md):
 *  - Target lock: only the single [targetPackage] is ever captured or touched. Screens from
 *    any other app (notifications, dialer, launcher, permission dialogs...) are NEVER
 *    screenshotted; we press back / relaunch the target, and abort if we can't get back.
 *  - Sensitive targets refused: banking/payments/messaging/mail/social/photos/settings-style
 *    packages are rejected up front unless `-e i_accept_sensitive_target yes` is passed.
 *  - Dangerous-action denylist: elements whose label/description/id look like pay, send,
 *    delete, logout, call, post, share, subscribe, ... are never tapped (logged instead).
 *  - Budgets: max steps AND max wall-clock minutes, so a run always ends.
 *  - Storage: output goes ONLY to this app's private external dir
 *    (/sdcard/Android/data/com.revrag.explorer/files/knowledge_pack/...), which the gallery
 *    does not index and which is deleted automatically when the explorer is uninstalled.
 *    Nothing is written anywhere else on the phone.
 *  - Observe mode (`-e mode observe`): no taps, no typing, no scrolling, no back presses.
 *    You navigate by hand; it just captures each new screen of the target app.
 *
 * Explore mode, per step in priority order:
 *  1. Verify the target app is in the foreground (else recover; never capture).
 *  2. Dump accessibility tree, compute STRUCTURAL hash, save screenshot + tree.
 *  3. Fill any unfilled text field with FAKE test data (login/OTP/KYC gates).
 *  4. Tap the next untried, non-dangerous clickable element.
 *  5. Scroll once for off-screen content.
 *  6. Back out.
 *
 * Instrumentation args (gradle: -Pandroid.testInstrumentationRunnerArguments.<name>=<value>):
 *   target_package   app to explore (default org.wikipedia.alpha)
 *   mode             explore | observe (default explore)
 *   max_steps        default 100
 *   max_minutes      default 10
 *   raw_subdir       write under knowledge_pack/raw_<name> (light/dark passes)
 *   i_accept_sensitive_target  "yes" to override the sensitive-package refusal
 */

package com.revrag.explorer

import android.graphics.Rect
import android.util.Log
import androidx.test.platform.app.InstrumentationRegistry
import androidx.test.uiautomator.By
import androidx.test.uiautomator.UiDevice
import androidx.test.uiautomator.UiObject2
import org.junit.Test
import java.io.File
import java.security.MessageDigest

data class ElementInfo(
    val resourceId: String?,
    val text: String?,
    val contentDesc: String?,
    val className: String?,
    val packageName: String?,
    val clickable: Boolean,
    val focusable: Boolean,
    val isPassword: Boolean,
    val bounds: Rect
) {
    /** Heuristic: editable text inputs are focusable and look like an EditText. */
    val isEditableField: Boolean
        get() = focusable && (className?.contains("EditText", ignoreCase = true) == true)

    val label: String
        get() = text ?: contentDesc ?: resourceId?.substringAfterLast('/') ?: className ?: "unlabeled element"
}

data class ScreenState(
    val hash: String,
    val elements: List<ElementInfo>,
    val treeXml: String
)

class AppExplorer {

    companion object {
        private const val TAG = "AppExplorer"

        /** Substrings that mark a package as too sensitive to drive automatically. */
        val SENSITIVE_PACKAGE_HINTS = listOf(
            "bank", "pay", "upi", "wallet", "finance", "money", "trade", "trading", "invest",
            "crypto", "loan", "insur", "whatsapp", "telegram", "signal", "messag", "mms", "sms",
            "dialer", "contacts", "mail", "outlook", "photos", "gallery", "camera", "settings",
            "instagram", "facebook", "twitter", "snapchat", "linkedin", "phonepe", "paytm",
            "amazon", "flipkart", "authenticator", "vault", "password", "keep", "drive",
            "android.vending", "com.google.android.gm", "packageinstaller", "permissioncontroller"
        )

        /** Element labels/ids matching this are never tapped. Word-ish boundaries so e.g.
         *  "payment history" is blocked but "display" is not. */
        val DANGEROUS_ACTION = Regex(
            """(?i)(^|[^a-z])(pay|payment|buy|purchase|checkout|place[ _]?order|order[ _]?now|""" +
            """send|transfer|withdraw|deposit|donate|delete|remove|erase|clear|wipe|discard|""" +
            """reset|log[ _]?out|sign[ _]?out|deactivate|close[ _]?account|uninstall|""" +
            """call|dial|sms|post|publish|tweet|share|invite|subscribe|upgrade|renew|""" +
            """report|block|unfollow|unsubscribe|accept|allow|grant|install|download|""" +
            """confirm|approve|authori[sz]e|book|reserve|rate|review)([^a-z]|$)"""
        )
    }

    private val device: UiDevice =
        UiDevice.getInstance(InstrumentationRegistry.getInstrumentation())
    private val args = InstrumentationRegistry.getArguments()

    private val targetPackage: String = args.getString("target_package")?.trim()?.ifBlank { null }
        ?: "org.wikipedia.alpha"
    private val observeMode: Boolean = args.getString("mode")?.trim()?.lowercase() == "observe"
    private val maxSteps: Int = args.getString("max_steps")?.toIntOrNull() ?: 100
    private val maxMillis: Long = (args.getString("max_minutes")?.toLongOrNull() ?: 10L) * 60_000L
    private val acceptSensitive: Boolean = args.getString("i_accept_sensitive_target") == "yes"
    private val rawSubdir: String? = args.getString("raw_subdir")

    /** App-private external dir: not indexed by gallery, removed on uninstall, adb-pullable. */
    private val outDir: File = run {
        val base = InstrumentationRegistry.getInstrumentation().targetContext.getExternalFilesDir(null)
            ?: error("External files dir unavailable")
        val dir = File(base, if (rawSubdir.isNullOrBlank()) "knowledge_pack/raw" else "knowledge_pack/raw_$rawSubdir")
        dir.deleteRecursively()          // our own sandbox only -- fresh run each time
        dir.mkdirs()
        File(base, "knowledge_pack/.nomedia").apply { parentFile?.mkdirs(); createNewFile() }
        dir
    }

    private val visitedHashes = HashSet<String>()
    private val triedElementsByScreen = HashMap<String, MutableSet<String>>()
    private val filledFieldsByScreen = HashMap<String, MutableSet<String>>()
    private val scrolledScreens = HashSet<String>()

    /** FAKE test data only -- never put real credentials/phone numbers here. */
    private val testDataByHint: List<Pair<String, String>> = listOf(
        "otp" to "123456",
        "pin" to "123456",
        "password" to "Test@1234",
        "confirm" to "Test@1234",
        "email" to "tester@example.com",
        "phone" to "9999999999",
        "mobile" to "9999999999",
        "username" to "test_user",
        "search" to "test",
        "name" to "Test User"
    )
    private val fallbackTestValue = "Test123"

    private val transitionsFile = File(outDir, "transitions.jsonl")
    private val safetyLogFile = File(outDir, "safety_log.jsonl")

    private val stuckLimit = 3
    private val offTargetLimit = 3
    private var consecutiveRepeats = 0
    private var consecutiveOffTarget = 0
    private var lastHash: String? = null
    private var stepCount = 0
    private val startedAt = System.currentTimeMillis()

    private var pendingTransition: Triple<String, String, String>? = null

    @Test
    fun explore() {
        assertTargetAllowed()
        writeRunInfo()
        launchTarget()
        if (observeMode) observeLoop() else exploreLoop()
        logSafety("run_end", "steps=$stepCount screens=${visitedHashes.size}")
        Log.i(TAG, "Done: $stepCount steps, ${visitedHashes.size} unique screens -> ${outDir.absolutePath}")
    }

    // ---------- safety gates ----------

    private fun assertTargetAllowed() {
        val pkg = targetPackage.lowercase()
        val hit = SENSITIVE_PACKAGE_HINTS.firstOrNull { it in pkg }
        if (hit != null && !acceptSensitive) {
            throw IllegalStateException(
                "Refusing to explore '$targetPackage' (matches sensitive hint '$hit'). " +
                "Use a demo app or test account; override only with -e i_accept_sensitive_target yes."
            )
        }
        if (hit != null) logSafety("sensitive_override", "target=$targetPackage hint=$hit")
    }

    private fun budgetLeft(): Boolean =
        stepCount < maxSteps && System.currentTimeMillis() - startedAt < maxMillis

    /** True when the target app owns the foreground. Never capture or act otherwise. */
    private fun ensureOnTarget(): Boolean {
        if (device.currentPackageName == targetPackage) {
            consecutiveOffTarget = 0
            return true
        }
        consecutiveOffTarget++
        logSafety("off_target", "foreground=${device.currentPackageName}")
        pendingTransition = null
        if (observeMode) return false      // never act in observe mode; just wait
        if (consecutiveOffTarget >= offTargetLimit) {
            // Back didn't help -- relaunch target directly instead of poking the foreign app.
            launchTarget()
            if (device.currentPackageName != targetPackage) {
                throw IllegalStateException("Lost the target app (foreground=${device.currentPackageName}); aborting for safety.")
            }
            consecutiveOffTarget = 0
            return true
        }
        device.pressBack()
        device.waitForIdle()
        Thread.sleep(800)
        return false
    }

    private fun isDangerous(el: ElementInfo): Boolean {
        val hay = listOfNotNull(el.text, el.contentDesc, el.resourceId?.substringAfterLast('/'))
            .joinToString(" ")
            .replace('_', ' ')
        return DANGEROUS_ACTION.containsMatchIn(hay)
    }

    // ---------- loops ----------

    private fun exploreLoop() {
        while (budgetLeft()) {
            stepCount++
            device.waitForIdle()
            if (!ensureOnTarget()) continue

            val state = captureState()
            persistState(state)
            flushPendingTransition(toHash = state.hash)

            consecutiveRepeats = if (state.hash == lastHash) consecutiveRepeats + 1 else 0
            lastHash = state.hash

            if (consecutiveRepeats >= stuckLimit) {
                pendingTransition = Triple(state.hash, "BACK", "system back button")
                if (!device.pressBack()) break
                consecutiveRepeats = 0
                continue
            }

            // Priority 1: fill a not-yet-filled text field with fake data.
            val filled = filledFieldsByScreen.getOrPut(state.hash) { mutableSetOf() }
            val nextField = state.elements.firstOrNull { el ->
                el.isEditableField && el.packageName == targetPackage && elementKey(el) !in filled
            }
            if (nextField != null) {
                filled.add(elementKey(nextField))
                fillTextField(nextField, inferTestValue(nextField))
                continue
            }

            // Priority 2: tap the next untried, safe clickable element of the target app.
            val tried = triedElementsByScreen.getOrPut(state.hash) { mutableSetOf() }
            var nextElement: ElementInfo? = null
            for (el in state.elements) {
                if (!el.clickable || el.packageName != targetPackage || elementKey(el) in tried) continue
                if (isDangerous(el)) {
                    tried.add(elementKey(el))
                    logSafety("blocked_tap", el.label, state.hash)
                    continue
                }
                nextElement = el
                break
            }
            if (nextElement != null) {
                tried.add(elementKey(nextElement))
                pendingTransition = Triple(state.hash, elementKey(nextElement), nextElement.label)
                tapElement(nextElement)
                continue
            }

            // Priority 3: scroll once for more content.
            if (state.hash !in scrolledScreens) {
                scrolledScreens.add(state.hash)
                pendingTransition = Triple(state.hash, "SCROLL_DOWN", "scroll down for more content")
                scrollScreenDown()
                continue
            }

            // Priority 4: back out.
            pendingTransition = Triple(state.hash, "BACK", "system back button")
            if (!device.pressBack()) break
        }
    }

    /** Hands-off: the human navigates; we only capture new target-app screens. */
    private fun observeLoop() {
        while (budgetLeft()) {
            Thread.sleep(1500)
            device.waitForIdle()
            if (!ensureOnTarget()) continue
            val state = captureState()
            if (state.hash == lastHash) continue
            stepCount++
            lastHash?.let { pendingTransition = Triple(it, "MANUAL", "manual navigation") }
            persistState(state)
            flushPendingTransition(toHash = state.hash)
            lastHash = state.hash
        }
    }

    /** Launches the target via the shell: Android 11+ package-visibility rules hide other
     *  apps from this test APK's PackageManager, but the shell user can see and start them. */
    private fun launchTarget() {
        val installed = device.executeShellCommand("pm path $targetPackage").trim()
        if (!installed.startsWith("package:")) {
            throw IllegalStateException("Target '$targetPackage' is not installed on this device.")
        }
        if (device.currentPackageName != targetPackage) {
            device.executeShellCommand("monkey -p $targetPackage -c android.intent.category.LAUNCHER 1")
        }
        device.waitForIdle()
        Thread.sleep(3000)
        if (device.currentPackageName != targetPackage) {
            throw IllegalStateException(
                "Could not bring '$targetPackage' to the foreground (foreground=${device.currentPackageName})."
            )
        }
    }

    // ---------- capture ----------

    private fun captureState(): ScreenState {
        val treeFile = File(outDir, "tmp_tree.xml")
        device.dumpWindowHierarchy(treeFile)
        val treeXml = treeFile.readText()
        treeFile.delete()

        val elements = parseElements(treeXml)
        // Structural signature over the TARGET app's nodes only, excluding bounds/pixels,
        // so the same logical screen hashes identically across scans.
        val signature = elements
            .filter { it.packageName == null || it.packageName == targetPackage }
            .map { "${it.resourceId ?: ""}|${it.className ?: ""}|${it.text?.isNotBlank() ?: false}|${it.clickable}" }
            .sorted()
            .joinToString("\n")
        return ScreenState(sha256(signature), elements, treeXml)
    }

    private fun persistState(state: ScreenState) {
        val screenDir = File(outDir, state.hash).apply { mkdirs() }
        if (state.hash !in visitedHashes) {
            visitedHashes.add(state.hash)
            File(screenDir, "tree.xml").writeText(state.treeXml)
        }
        // Last-moment check: never save a screenshot of a foreign app.
        if (device.currentPackageName == targetPackage) {
            device.takeScreenshot(File(screenDir, "screenshot_$stepCount.png"))
        }
    }

    private fun tapElement(el: ElementInfo) {
        val obj: UiObject2? = when {
            el.resourceId != null -> device.findObject(By.res(el.resourceId))
            el.text != null -> device.findObject(By.text(el.text))
            else -> null
        }
        if (obj != null) obj.click() else device.click(el.bounds.centerX(), el.bounds.centerY())
        device.waitForIdle()
    }

    private fun flushPendingTransition(toHash: String) {
        val (fromHash, elementKey, elementLabel) = pendingTransition ?: return
        val line = """{"from_hash":${json(fromHash)},"element_key":${json(elementKey)},""" +
            """"element_label":${json(elementLabel)},"to_hash":${json(toHash)}}"""
        transitionsFile.appendText(line + "\n")
        pendingTransition = null
    }

    private fun logSafety(event: String, detail: String, screen: String? = null) {
        val line = """{"t":${System.currentTimeMillis()},"event":${json(event)},""" +
            """"detail":${json(detail)},"screen":${json(screen ?: "")}}"""
        safetyLogFile.appendText(line + "\n")
        Log.i(TAG, "[safety] $event $detail")
    }

    private fun writeRunInfo() {
        File(outDir, "run_info.json").writeText(
            """{"target_package":${json(targetPackage)},"mode":${json(if (observeMode) "observe" else "explore")},""" +
            """"max_steps":$maxSteps,"max_minutes":${maxMillis / 60_000},"started_at":$startedAt}"""
        )
    }

    private fun json(s: String): String = buildString {
        append('"')
        for (c in s) when (c) {
            '"' -> append("\\\""); '\\' -> append("\\\\")
            '\n' -> append("\\n"); '\r' -> append("\\r"); '\t' -> append("\\t")
            else -> if (c < ' ') append(String.format("\\u%04x", c.code)) else append(c)
        }
        append('"')
    }

    private fun elementKey(el: ElementInfo): String =
        el.resourceId ?: "${el.className}:${el.text}:${el.bounds}"

    private fun sha256(input: String): String =
        MessageDigest.getInstance("SHA-256").digest(input.toByteArray()).joinToString("") { "%02x".format(it) }

    // ---------- XML parsing ----------

    private fun parseElements(xml: String): List<ElementInfo> {
        val nodeTagRegex = Regex("""<node\b[^>]*>""")
        val boundsRegex = Regex("""\[(\d+),(\d+)\]\[(\d+),(\d+)\]""")
        return nodeTagRegex.findAll(xml).mapNotNull { m ->
            val tag = m.value
            val (l, t, r, b) = (boundsRegex.find(attrValue(tag, "bounds") ?: "") ?: return@mapNotNull null).destructured
            ElementInfo(
                resourceId = attrValue(tag, "resource-id")?.ifBlank { null },
                text = attrValue(tag, "text")?.ifBlank { null }?.let(::unescapeXml),
                contentDesc = attrValue(tag, "content-desc")?.ifBlank { null }?.let(::unescapeXml),
                className = attrValue(tag, "class")?.ifBlank { null },
                packageName = attrValue(tag, "package")?.ifBlank { null },
                clickable = attrValue(tag, "clickable") == "true",
                focusable = attrValue(tag, "focusable") == "true",
                isPassword = attrValue(tag, "password") == "true",
                bounds = Rect(l.toInt(), t.toInt(), r.toInt(), b.toInt())
            )
        }.toList()
    }

    private fun unescapeXml(s: String) = s.replace("&quot;", "\"").replace("&apos;", "'")
        .replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")

    /** Requires whitespace before the name so "clickable" doesn't match "long-clickable". */
    private fun attrValue(tag: String, name: String): String? =
        Regex("""(?:^|\s)$name="([^"]*)"""").find(tag)?.groupValues?.get(1)

    // ---------- form filling (fake data only) ----------

    private fun inferTestValue(el: ElementInfo): String {
        val hint = listOfNotNull(el.resourceId, el.text, el.contentDesc, el.className).joinToString(" ").lowercase()
        testDataByHint.firstOrNull { (h, _) -> h in hint }?.let { return it.second }
        return if (el.isPassword) "Test@1234" else fallbackTestValue
    }

    private fun fillTextField(el: ElementInfo, value: String) {
        val obj: UiObject2? = when {
            el.resourceId != null -> device.findObject(By.res(el.resourceId))
            else -> device.findObject(By.clazz(el.className ?: "android.widget.EditText"))
        }
        try {
            obj?.let { it.click(); it.text = value }
        } catch (_: Exception) {
            // Custom OTP boxes / read-only spinners may reject setText -- skip.
        }
        device.waitForIdle()
    }

    private fun scrollScreenDown() {
        val w = device.displayWidth
        val h = device.displayHeight
        device.swipe(w / 2, (h * 0.75).toInt(), w / 2, (h * 0.3).toInt(), 20)
        device.waitForIdle()
    }
}
