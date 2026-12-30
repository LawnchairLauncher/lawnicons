/*
 * Copyright 2026 Lawnchair Launcher
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

package app.lawnchair.lawnicons.data.repository.iconrequest

import android.graphics.drawable.Drawable
import app.lawnchair.lawnicons.data.model.Component
import app.lawnchair.lawnicons.data.model.SystemIconInfo
import org.junit.Assert.assertEquals
import org.junit.Test
import org.junit.runner.RunWith
import org.mockito.Mockito.mock
import org.mockito.junit.MockitoJUnitRunner

@RunWith(MockitoJUnitRunner::class)
class IconRequestBundlerTest {

    @Test
    fun `normalizeFileName converts to lowercase`() {
        assertEquals(
            "myapplication",
            IconRequestBundler.normalizeFileName("MyApplication"),
        )
    }

    @Test
    fun `normalizeFileName replaces spaces with underscores`() {
        assertEquals(
            "my_app_name",
            IconRequestBundler.normalizeFileName("My App Name"),
        )
    }

    @Test
    fun `normalizeFileName replaces ampersands with and`() {
        assertEquals(
            "app_and_co_premium",
            IconRequestBundler.normalizeFileName("App & Co. - Premium™"),
        )
    }

    @Test
    fun `normalizeFileName handles HTML encoded ampersands`() {
        assertEquals(
            "app_and_co",
            IconRequestBundler.normalizeFileName("App &amp; Co"),
        )
    }

    @Test
    fun `normalizeFileName removes apostrophes and backticks`() {
        assertEquals(
            "its_my_app",
            IconRequestBundler.normalizeFileName("It's My `App`"),
        )
    }

    @Test
    fun `normalizeFileName removes diacritics`() {
        assertEquals(
            "cafe_naive",
            IconRequestBundler.normalizeFileName("Café Naïve"),
        )
    }

    @Test
    fun `normalizeFileName handles leading digits`() {
        assertEquals(
            "_123_app",
            IconRequestBundler.normalizeFileName("123 App"),
        )
    }

    @Test
    fun `normalizeFileName does not prefix underscore for digits after letters`() {
        assertEquals(
            "app_123",
            IconRequestBundler.normalizeFileName("App 123"),
        )
    }

    @Test
    fun `normalizeFileName returns unnamed_icon for blank input`() {
        assertEquals(
            "unnamed_icon",
            IconRequestBundler.normalizeFileName("   "),
        )
    }

    @Test
    fun `normalizeFileName returns unnamed_icon for empty string`() {
        assertEquals(
            "unnamed_icon",
            IconRequestBundler.normalizeFileName(""),
        )
    }

    @Test
    fun `normalizeFileName preserves and for ampersand`() {
        assertEquals(
            "and",
            IconRequestBundler.normalizeFileName("@#$%&*()"),
        )
    }

    @Test
    fun `normalizeFileName handles leading and trailing underscores`() {
        assertEquals(
            "app_name",
            IconRequestBundler.normalizeFileName("__app_name__"),
        )
    }

    @Test
    fun `normalizeFileName collapses consecutive underscores`() {
        assertEquals(
            "app_name",
            IconRequestBundler.normalizeFileName("app___name"),
        )
    }

    @Test
    fun `normalizeFileName removes prefix before double tilde`() {
        assertEquals(
            "my_app",
            IconRequestBundler.normalizeFileName("some_prefix~~My App"),
        )
    }

    @Test
    fun `normalizeFileName trims whitespace after double tilde`() {
        assertEquals(
            "my_app",
            IconRequestBundler.normalizeFileName("some_prefix~~  My App  "),
        )
    }

    @Test
    fun `normalizeFileName handles double tilde without remaining name`() {
        assertEquals(
            "unnamed_icon",
            IconRequestBundler.normalizeFileName("some_prefix~~"),
        )
    }

    @Test
    fun `normalizeFileName with unsupported Unicode characters`() {
        assertEquals(
            "unnamed_icon",
            IconRequestBundler.normalizeFileName("Приложение"),
        )
    }

    @Test
    fun `createUniqueIconInfoList with empty list returns empty list`() {
        val result = IconRequestBundler.createUniqueIconInfoList(emptyList())

        assertEquals(emptyList<IconRequestBundler.UniqueIconInfo>(), result)
    }

    @Test
    fun `createUniqueIconInfoList with single item preserves name`() {
        val mockDrawable = mock(Drawable::class.java)
        val component = Component("com.app", "com.app.Activity")
        val icon = SystemIconInfo(
            drawable = mockDrawable,
            label = "My App",
            component = component,
        )

        val result = IconRequestBundler.createUniqueIconInfoList(listOf(icon))

        assertEquals(1, result.size)
        assertEquals("my_app", result[0].drawableName)
        assertEquals(icon, result[0].iconInfo)
    }

    @Test
    fun `createUniqueIconInfoList deduplicates with numeric suffix`() {
        val mockDrawable = mock(Drawable::class.java)
        val component1 = Component("com.app1", "com.app1.Activity")
        val component2 = Component("com.app2", "com.app2.Activity")
        val icon1 = SystemIconInfo(
            drawable = mockDrawable,
            label = "Same Name",
            component = component1,
        )
        val icon2 = SystemIconInfo(
            drawable = mockDrawable,
            label = "Same Name",
            component = component2,
        )

        val result = IconRequestBundler.createUniqueIconInfoList(listOf(icon1, icon2))

        assertEquals(2, result.size)
        assertEquals("same_name", result[0].drawableName)
        assertEquals("same_name_1", result[1].drawableName)
    }

    @Test
    fun `createUniqueIconInfoList handles three collisions`() {
        val mockDrawable = mock(Drawable::class.java)
        val icons = (1..3).map { i ->
            SystemIconInfo(
                drawable = mockDrawable,
                label = "Collide",
                component = Component("com.app$i", "com.app$i.Activity"),
            )
        }

        val result = IconRequestBundler.createUniqueIconInfoList(icons)

        assertEquals(3, result.size)
        assertEquals("collide", result[0].drawableName)
        assertEquals("collide_1", result[1].drawableName)
        assertEquals("collide_2", result[2].drawableName)
    }

    @Test
    fun `createUniqueIconInfoList handles partial collisions`() {
        val mockDrawable = mock(Drawable::class.java)
        val component1 = Component("com.app1", "com.app1.Activity")
        val component2 = Component("com.app2", "com.app2.Activity")
        val component3 = Component("com.app3", "com.app3.Activity")
        val icon1 = SystemIconInfo(
            drawable = mockDrawable,
            label = "App A",
            component = component1,
        )
        val icon2 = SystemIconInfo(
            drawable = mockDrawable,
            label = "App A",
            component = component2,
        )
        val icon3 = SystemIconInfo(
            drawable = mockDrawable,
            label = "App B",
            component = component3,
        )

        val result = IconRequestBundler.createUniqueIconInfoList(listOf(icon1, icon2, icon3))

        assertEquals(3, result.size)
        assertEquals("app_a", result[0].drawableName)
        assertEquals("app_a_1", result[1].drawableName)
        assertEquals("app_b", result[2].drawableName)
    }

    @Test
    fun `createUniqueIconInfoList normalizes different variations to same name`() {
        val mockDrawable = mock(Drawable::class.java)
        val component1 = Component("com.app1", "com.app1.Activity")
        val component2 = Component("com.app2", "com.app2.Activity")
        val icon1 = SystemIconInfo(
            drawable = mockDrawable,
            label = "café",
            component = component1,
        )
        val icon2 = SystemIconInfo(
            drawable = mockDrawable,
            label = "CAFÉ",
            component = component2,
        )

        val result = IconRequestBundler.createUniqueIconInfoList(listOf(icon1, icon2))

        assertEquals(2, result.size)
        assertEquals("cafe", result[0].drawableName)
        assertEquals("cafe_1", result[1].drawableName)
    }

    @Test
    fun `createUniqueIconInfoList preserves icon info correctly`() {
        val mockDrawable = mock(Drawable::class.java)
        val component = Component("com.example", "com.example.Activity")
        val originalIcon = SystemIconInfo(
            drawable = mockDrawable,
            label = "Original",
            component = component,
        )

        val result = IconRequestBundler.createUniqueIconInfoList(listOf(originalIcon))

        assertEquals(originalIcon, result[0].iconInfo)
        assertEquals("original", result[0].drawableName)
    }

    @Test
    fun `formatPointsJson formats points map correctly`() {
        val component1 = Component("com.a", "com.a.MainActivity")
        val component2 = Component("com.b", "com.b.MainActivity")
        val component3 = Component("com.c", "com.c.ZeroActivity")

        val pointsMap = mapOf(
            component1 to 5,
            component2 to 3,
            component3 to 0,
        )

        val jsonString = IconRequestBundler.formatPointsJson(pointsMap)
        assertEquals(
            "{\"com.a/com.a.MainActivity\":5,\"com.b/com.b.MainActivity\":3}",
            jsonString,
        )
    }
}
