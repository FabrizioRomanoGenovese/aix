package org.nigredo.aix.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

/** Small Markdown subset: fenced code, headings, bullets, **bold**, *italic*, `code`, [links](x). */
@Composable
fun Markdown(text: String, modifier: Modifier = Modifier) {
    val blocks = remember(text) { splitFences(text) }
    val codeBg = MaterialTheme.colorScheme.surfaceVariant
    val inlineBg = codeBg.copy(alpha = 0.8f)
    SelectionContainer {
        Column(modifier) {
            blocks.forEach { (isCode, body) ->
                if (isCode) {
                    Text(
                        body.trimEnd('\n'),
                        fontFamily = Mono, fontSize = 12.sp, lineHeight = 16.sp,
                        modifier = Modifier.padding(vertical = 4.dp).fillMaxWidth().clip(RoundedCornerShape(8.dp))
                            .background(codeBg).horizontalScroll(rememberScrollState()).padding(10.dp),
                    )
                } else {
                    body.trim('\n').split("\n").forEach { line ->
                        val h = Regex("^(#{1,4})\\s+(.*)").find(line)
                        when {
                            h != null -> Text(
                                inline(h.groupValues[2], inlineBg),
                                style = if (h.groupValues[1].length <= 2) MaterialTheme.typography.titleMedium else MaterialTheme.typography.titleSmall,
                                modifier = Modifier.padding(top = 6.dp, bottom = 2.dp),
                            )
                            Regex("^\\s*([-*•]|\\d+\\.)\\s+").containsMatchIn(line) -> {
                                val m = Regex("^(\\s*)([-*•]|\\d+\\.)\\s+(.*)").find(line)!!
                                val bullet = if (m.groupValues[2].endsWith(".")) m.groupValues[2] else "•"
                                Text(
                                    inline("$bullet ${m.groupValues[3]}", inlineBg),
                                    style = MaterialTheme.typography.bodyMedium,
                                    modifier = Modifier.padding(start = (8 + m.groupValues[1].length * 4).dp),
                                )
                            }
                            line.isBlank() -> Text("", fontSize = 6.sp)
                            else -> Text(inline(line, inlineBg), style = MaterialTheme.typography.bodyMedium)
                        }
                    }
                }
            }
        }
    }
}

private fun splitFences(s: String): List<Pair<Boolean, String>> {
    val out = mutableListOf<Pair<Boolean, String>>()
    val parts = s.split(Regex("^```[^\\n]*$", RegexOption.MULTILINE))
    parts.forEachIndexed { i, p -> if (p.isNotEmpty()) out += (i % 2 == 1) to p }
    return out
}

private val INLINE = Regex("(`[^`]+`)|(\\*\\*[^*]+\\*\\*)|(\\*[^*\\s][^*]*\\*)|(\\[[^\\]]+\\]\\([^)]+\\))")

fun inline(s: String, codeBg: Color): AnnotatedString = buildAnnotatedString {
    var i = 0
    for (m in INLINE.findAll(s)) {
        append(s.substring(i, m.range.first))
        val t = m.value
        when {
            t.startsWith("`") -> withStyle(SpanStyle(fontFamily = Mono, background = codeBg, fontSize = 13.sp)) { append(t.trim('`')) }
            t.startsWith("**") -> withStyle(SpanStyle(fontWeight = FontWeight.Bold)) { append(t.removeSurrounding("**")) }
            t.startsWith("*") -> withStyle(SpanStyle(fontStyle = FontStyle.Italic)) { append(t.removeSurrounding("*")) }
            t.startsWith("[") -> withStyle(SpanStyle(color = Accent)) { append(t.substringAfter("[").substringBefore("]")) }
        }
        i = m.range.last + 1
    }
    append(s.substring(i))
}
